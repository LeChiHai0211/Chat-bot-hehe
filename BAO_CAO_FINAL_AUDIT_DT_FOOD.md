# BÁO CÁO FINAL MASTER AUDIT — DT FOOD CHATBOT

## 1. Tổng quan
- **Thư mục / Phiên bản kiểm tra:** `C:\chat-bot-DT`, nhánh `lehai0211` (commit gốc `5f55afa`, giữ nguyên ref backup `backup/pre-upstream-sync-67c08ff` tại `50f7248`).
- **Ngày kiểm tra:** 2026-12-16.
- **Phạm vi kiểm tra:** Toàn bộ mã nguồn `app/`, `tests/`, các báo cáo trước (`BAO_CAO_TONG_KET_DU_AN.md`, `BAO_CAO_AUDIT_KHAC_PHUC_VA_KIEM_THU_DT_FOOD.md`, `BAO_CAO_AUDIT_KHAC_PHUC_VA_KIEM_THU_DOT_CUOI_DT_FOOD.md`), database schema & migrations (`001`–`006`), `pyproject.toml`, `uv.lock`, `Dockerfile`, `docker-compose.yml`, `render.yaml` và `.env.example`.
- **Trạng thái hệ thống:** Đã khắc phục toàn bộ lỗi CRITICAL, HIGH và MEDIUM phát hiện được ở mức mã nguồn & kiểm thử tự động (`297 passed, 0 failed, 0 skipped, 1 warning`); các tích hợp live bên ngoài chưa kiểm chứng thực tế do thiếu môi trường sandbox live và Docker daemon không chạy trên máy hiện tại.

---

## 2. Danh sách lỗi đã phát hiện & khắc phục

| Mã lỗi | Mức độ | File & vị trí | Nguyên nhân gốc | Cách khắc phục | Trạng thái |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **AUD-C01** | **CRITICAL** | `app/services/orders/order_service.py` (`build_order_idempotency_key`, `create_order_atomic`) & `app/services/chat_service.py` (`_create_order_tx`) | `OrderService` dùng fingerprint `(phone, product, quantity, address)` mà không nhận `draft_order_id`, khiến 2 đơn hợp lệ giống nhau trong cùng hội thoại bị coi là duplicate; đồng thời `UPDATE order_drafts` đóng mọi draft mở của `(team, user, conv)`. | Thêm Migration `006` (`orders.draft_order_id` + unique partial index `idx_orders_team_draft`), truyền `draft_order_id` từ `ChatService._create_order_tx` xuống `OrderService`, khóa đóng draft theo đúng `draft_order_id` và giữ tương thích ngược khi `draft_order_id=None`. | **Đã sửa & kiểm chứng** |
| **AUD-C02** | **CRITICAL** | `app/db.py` (`claim_tool_execution`, `complete_tool_execution`) & `app/services/chat_service.py` (`_wrap_idempotent_order_tool`) | `claim_tool_execution` mặc định `lease_owner="worker"`, trả về row cũ khi reclaim, và `complete_tool_execution` cập nhật theo mỗi `idempotency_key` không kiểm tra `status='running' AND lease_owner=?`, chưa có `heartbeat_tool_execution`. Worker cũ mất lease có thể ghi đè worker mới. | Tạo `uuid.uuid4().hex` làm `owner_token` cho mỗi lần claim/chạy; trả về row mới khi claim/reclaim; thêm `heartbeat_tool_execution()`; `complete_tool_execution()` fencing bằng `WHERE idempotency_key=? AND status='running' AND lease_owner=?` và kiểm tra `rowcount==1`. | **Đã sửa & kiểm chứng** |
| **AUD-H01** | **HIGH** | `app/services/tool_registry.py` (`validate_call`, `execute`) & `app/services/chat_service.py` (`_build_transactional_order_tool`, `chat`) | `ToolRegistry` fail-open khi `args_schema` là `None` (webhook-only) hoặc chưa hỗ trợ Pydantic v1; không bắt exception lúc `invoke`; coi output bắt đầu bằng `"LỖI:"` là `ok=True`; `ChatService` từng fallback sang agent tổng quát khi LLM gọi tool không đăng ký lúc `is_order_confirm`. | Bắt buộc `_CreateOrderToolSchema` trên `create_order_in_sheet`, fail-closed qua `inspect.signature` nếu thiếu schema, chuyển `"LỖI..."` và exception thành `ok=False`, và chặn rơi xuống general agent khi `tool_calls` chứa tool chưa đăng ký ở lượt xác nhận đơn. | **Đã sửa & kiểm chứng** |
| **AUD-H02** | **HIGH** | `app/services/orders/order_draft.py` (`merge_slots`, `close_draft`, `recalculate_totals`) | `merge_slots` chỉ khóa 4 trường sản phẩm/giá, chưa bảo vệ `gift_quantity`, `subtotal`, `discount`, `shipping_fee`, `total_amount` khỏi ghi đè tùy ý từ caller/LLM; `close_draft` chưa đối chiếu `draft_order_id`. | Bảo vệ nhóm trường tính toán trừ khi qua `recalculate_totals()` (tính bởi `PriceCalculator`) hoặc `explicit_product_change=True`; bổ sung lọc `draft_order_id` trong `close_draft()`. | **Đã sửa & kiểm chứng** |
| **AUD-H03** | **HIGH** | `app/services/orders/order_draft.py` (`resolve_short_reply`) | Ánh xạ `"00"`, `"0"`, `"ờ số nhà đó"` thành `no_house_number=True` một cách máy móc. | Chuyển `"00"`, `"0"`, `"ờ số nhà đó"` sang `action="clarify_house_number"` (không đặt `no_house_number=True`); chỉ đặt `no_house_number=True` khi khách xác nhận rõ không có số nhà. | **Đã sửa trước đó & giữ kiểm chứng** |
| **AUD-H04** | **HIGH** | `app/services/orders/order_outbox.py` (`_update_order_sync_status`, `process_once`) | `sink.send_order()` không có `try/except`; `_update_order_sync_status()` đánh dấu `failed` khi có `dead_letter` dù destination khác còn `pending`/`retry`. | Bọc `try/except` phân loại retry/dead-letter ngay; trả `partial` khi còn destination chưa kết thúc hoặc có hỗn hợp `delivered`/`dead_letter`. | **Đã sửa trước đó & giữ kiểm chứng** |
| **AUD-M01** | **MEDIUM** | `app/services/consultation/context_manager.py` (`detect_intent`) & `app/services/consultation/decision_engine.py` | Substring `"gia"` khớp nhầm vào `"giao hang"`; `"Có bán yến tươi không?"` chưa trả lời sản phẩm có sẵn trước khi hỏi/giới thiệu KM; thiếu kiểm tra tồn kho (`wants_inventory`). | Kiểm tra `policy_inquiry` trước và dùng `\bgia\b`; trả lời thông tin sản phẩm trước khuyến mãi và đánh dấu thiếu dữ liệu tồn kho khi được hỏi. | **Đã sửa trước đó & giữ kiểm chứng** |
| **AUD-M02** | **MEDIUM** | `app/main.py`, `pyproject.toml`, `uv.lock` | Lặp `rag_service.warmup()` liên tiếp trong `app/main.py`; thiếu 4 dependency FAISS/HuggingFace trong `pyproject.toml`; chưa tự động nạp `KnowledgeCatalogService` khi startup nên `product_catalog` trên DB thực tế còn trống. | Xóa đoạn `warmup` lặp; tự động gọi `knowledge_catalog.import_from_knowledge_items()` khi `product_catalog` rỗng lúc startup; bổ sung 4 dependency (`faiss-cpu`, `langchain-community`, `langchain-huggingface`, `sentence-transformers`), `uv lock --check` & `uv sync --locked --dry-run` đều thoát mã `0`. | **Đã sửa & xác minh** |
| **AUD-H05** | **HIGH** | `app/services/consultation/promotion_engine.py`, `knowledge_catalog.py`, `decision_engine.py`, `response_guardrail.py`, `chat_service.py` | `PromotionCalculator` chưa được nối vào luồng `ChatService` + `DecisionEngine` + `ResponseGuardrail`, dẫn tới runtime live (tin nhắn `ID 315-320`) LLM tự nhẩm sai mua 7 thố yến tươi được tặng 1 thành 8 thố; `DT-YS70` ghi chú "Mã bổ sung (Báo cáo)" dễ bị nạp nhầm làm promo. | Thêm `PromotionRule.from_catalog_row()` & `extract_requested_quantity()`, giữ `qty` qua nhiều lượt hội thoại, ép tính toán bằng `PriceCalculator` trong `DecisionEngine`, chặn `PROMO_MATH_MISMATCH` trong `ResponseGuardrail`, và loại trừ `"mã bổ sung"` khi import promo. | **Đã sửa & kiểm chứng** |
| **AUD-H06** | **HIGH** | `app/services/chat_service.py` (`_sync_order_draft_from_turn`, `_is_order_slot_filling_turn`), `validators.py`, `order_draft.py`, `knowledge_service.py` | `OrderDraftService` chưa tự động rút trích/lưu slot từ lượt đặt hàng thực tế (`order_drafts` trống trên DB live); `"đường DT8"` / `"ý anh là Đường DT8 để giao hàng á em"` bị `ProductUnderstanding` khớp nhầm sang `"không đường"` / `"4 vị"`; `validate_address` sót địa chỉ có nhiều dấu phẩy kết hợp đoạn thiếu phẩy (`"Đường DT8, Thôn Tân sơn xa Tan Định, Khánh Hòa"`) và `"dt8".isdigit()==False`. | Thêm `_sync_order_draft_from_turn()` & `_is_order_slot_filling_turn()` bỏ qua `ProductUnderstanding` ở lượt điền slot giao hàng, quét fallback từng segment trong `validate_address`, kiểm tra ký tự số trong token (`any(ch.isdigit())`), và giữ nguyên `detail`/`hamlet` khi ghép `road_hint`. | **Đã sửa & kiểm chứng** |
| **AUD-L01** | **LOW** | `app/services/rag_service.py` | `DeprecationWarning` từ `langchain_community.vectorstores.FAISS`. | Ghi nhận cảnh báo; giữ nguyên để bảo toàn Versioned FAISS đang hoạt động ổn định. | **Chờ nâng cấp dài hạn** |

---

## 3. Danh sách file thay đổi (so với HEAD gốc trước đợt Audit)
- **Thay đổi mã nguồn & cấu hình:**
  - `app/db.py`: Lease UUID, `heartbeat_tool_execution()`, owner fencing trong `complete_tool_execution()`, trả row mới khi reclaim.
  - `app/db_migrations.py`: Migration `005` (`tool_execution_lease`) & Migration `006` (`orders_draft_order_id`).
  - `app/main.py`: Loại bỏ `rag_service.warmup()` trùng lặp.
  - `app/services/tool_registry.py`: Fail-closed validation (Pydantic v1/v2 + signature), exception & business error `ok=False`.
  - `app/services/orders/order_draft.py`: Slot-locking, bảo vệ các trường tính toán, `recalculate_totals()`, `close_draft(draft_order_id=...)`, `merge_address_components()`, `resolve_short_reply()`, `build_structured_summary()`.
  - `app/services/orders/order_service.py`: Hỗ trợ `draft_order_id` idempotency & scoped closing, ràng buộc số lượng/tên khách, lưu `draft_order_id` vào `orders`.
  - `app/services/orders/order_outbox.py`: Bọc `try/except` quanh `sink.send_order()`, sửa `_update_order_sync_status()`.
  - `app/services/consultation/promotion_engine.py`: Mới (`PromotionRule`, `PromotionCalculator`, `PriceCalculator`, `compare_promotions`).
  - `app/services/consultation/context_manager.py`: Sửa `detect_intent` tránh va chạm `"gia"` / `"giao hang"`.
  - `app/services/consultation/decision_engine.py`: Trả lời sản phẩm trước khuyến mãi, kiểm tra `wants_inventory`, chống spam khuyến mãi.
  - `app/services/validators.py`: Nâng cấp `validate_address` hỗ trợ địa chỉ nông thôn không có số nhà & tách `area_resolved` / `deliverable` / `carrier_ready`.
  - `app/services/chat_service.py`: Tích hợp `ToolRegistry`, `_CreateOrderToolSchema`, `draft_order_id`, owner UUID token cho `tool_executions`, `OrderDraftService` trong `chat()`, xử lý `tool_use_failed` an toàn, thống nhất wording xác nhận nội bộ.
  - `pyproject.toml`, `uv.lock`: Khai báo & kiểm tra đồng bộ `faiss-cpu`, `langchain-community`, `langchain-huggingface`, `sentence-transformers`.
- **Kiểm thử bổ sung/cập nhật:** `tests/unit/test_stage1_foundation.py`, `tests/unit/test_promotion_price_and_draft.py`, `tests/integration/test_audit_e2e_and_regression.py`, `tests/integration/test_master_audit_fencing_and_e2e.py`, `tests/evaluation/test_120_scenarios_and_ai_eval.py`.

---

## 4. Database và Migration
- **Migration mới:** `005` (`tool_execution_lease`: `lease_owner`, `lease_expires_at`, `idx_tool_exec_status_lease`) và `006` (`orders_draft_order_id`: `orders.draft_order_id`, unique partial index `idx_orders_team_draft`).
- **Tương thích dữ liệu cũ:** Các đơn hàng/tool execution cũ có `draft_order_id IS NULL` hoặc `lease_owner IS NULL` vẫn đọc/recover an toàn (`WHERE draft_order_id IS NOT NULL AND draft_order_id != ''` không va chạm hàng cũ; `lease_expires_at IS NULL` được reclaim an toàn).
- **Backup & Integrity:** Database thật `storage/chatbot.db` không bị sửa hay chạy migration trong test; mọi kiểm thử chạy trên SQLite tạm; `backup/pre-upstream-sync-67c08ff` nguyên vẹn tại `50f7248`. Kiểm tra đồng thời đa tiến trình (`test_concurrent_multiprocess_migrations`) và toàn vẹn khóa ngoại đều PASS.

---

## 5. Kết quả kiểm thử (chạy thực tế sau chỉnh sửa cuối cùng)
Lệnh thực thi: `.\.venv\Scripts\pytest.exe -q --tb=short`

- **Tổng kết toàn bộ bộ test (`pytest -q --tb=short`):** **`297 passed, 0 failed, 0 skipped, 1 warning`** — Thời gian chạy: **`106.69s` (`0:01:46`)**.
- **Chi tiết theo nhóm file/thư mục thực tế:**
  - **Unit Tests (`tests/unit/`):** `55` collected — `55 passed, 0 failed, 0 skipped`.
  - **Integration Tests (`tests/integration/`, gồm Outbox, Handoff, Fencing, Security, Backup/Restore, Queue, Multi-turn E2E, hồi quy 7 thố `PROMO_MATH_MISMATCH` & lượt điền địa chỉ `Đường DT8`):** `35` collected — `35 passed, 0 failed, 0 skipped`.
  - **AI Evaluation & 120 Business Scenarios (`tests/evaluation/`):** `137` collected — `137 passed, 0 failed, 0 skipped`.
  - **Stress & Concurrency (`tests/stress/`):** `4` collected — `4 passed, 0 failed, 0 skipped`.
  - **Root API, Escalation, Knowledge, RAG & Validators (`tests/test_*.py`):** `66` collected (`15 + 18 + 7 + 22 + 4`) — `66 passed, 0 failed, 0 skipped`.
- **Runtime startup (môi trường cô lập `TestClient` + temp DB):** `GET /health` → `200 {'status': 'ok'}`, `GET /health/ready` → `200 ready`, `schema_migrations` → `['001', '002', '003', '004', '005', '006']`.
- **Docker clean build & startup:** **`NOT VERIFIED`** (`docker info` trả exit code `1` do Docker Desktop daemon chưa khởi động trên máy).

---

## 6. Kiểm tra tích hợp

| Dịch vụ / Provider | Mock verified | Integration verified (local/sandbox) | Live verified | Trạng thái |
| :--- | :---: | :---: | :---: | :--- |
| **Groq LLM (`qwen/qwen3.8-27b`)** | Có | Có (`LLMRouter` fallback/400/429 mock) | Không | **Mock & Integration verified; Live `NOT VERIFIED`** |
| **Facebook Messenger Webhook & Graph API** | Có | Có (HMAC, SQLite queue, batch dedup) | Không | **Mock & Integration verified; Live `NOT VERIFIED`** |
| **Google Sheets (`DonHang` + `Cần hỗ trợ`)** | Có | Có (`FakeGSpreadClient` + `OrderOutbox` retry) | Không | **Mock & Integration verified; Live `NOT VERIFIED`** (mức bảo đảm hiện tại khi thiếu cột `MaDonHang` là *at-least-once*, có race nhỏ khi check-then-append nếu nhiều worker không dùng chung khóa Sheet) |
| **Webhook Order Sink** | Có | Có (`Idempotency-Key`, HMAC, HTTP error) | Không | **Mock & Integration verified; Live `NOT VERIFIED`** |
| **Embedding Providers (HF Local / Gemini / OpenAI / HF Router)** | Có | Có (`FakeDeterministicEmbeddings`, E5, fallback BM25) | Không | **Mock & Integration verified; Live `NOT VERIFIED`** |

---

## 7. Rủi ro còn lại
1. **3 dữ liệu DT Food giữ trạng thái `pending_verification` (chưa xác minh nghiệp vụ):**
   - Pháp nhân: `Công ty Cổ phần DT FOOD` vs `Công ty TNHH DT Food`.
   - Barcode `DT-YT800`: `8936150492261` vs `8938548844386`.
   - Khuyến mãi `DT-YS70`: không nhất quán giữa mục II và ghi chú mục III.
2. **Các tích hợp live thật & Docker build:** Groq API thật, Meta Messenger Page thật, Google Sheets thật và Docker Desktop build chưa được chạy xác thực trực tiếp trên môi trường thật.
3. **Mức bảo đảm Google Sheets:** Cơ chế `check_order_exists()` + `append_row()` vẫn là *at-least-once* có kiểm soát (nếu mất mạng ngay sau khi Google Sheets nhận `append_row` nhưng có `MaDonHang`, retry lần sau sẽ chặn trùng; nếu cột `MaDonHang` bị xóa hoặc lookup lỗi thì có nguy cơ ghi trùng nếu không kiểm tra thủ công).
4. **Cảnh báo thư viện:** `DeprecationWarning` từ `langchain_community.vectorstores.FAISS`.

---

## 8. Kết luận

**`READY FOR STAGING`**

**Cơ sở đánh giá:** Toàn bộ lỗi CRITICAL/HIGH (trùng/mất đơn do thiếu `draft_order_id`, mất fencing lease `tool_executions`, lỗi tool calling không đăng ký/fallback mù, tính khuyến mãi/tổng tiền tự do, địa chỉ nông thôn, điền slot `OrderDraft` & `Đường DT8`, và lỗi `OrderOutboxWorker`) đã được xử lý triệt để bằng code và kiểm chứng qua **`297 passed, 0 failed, 0 skipped`** cùng migration `001`–`006` và kiểm tra `/health`, `/health/ready`. Chưa thể kết luận `READY FOR PRODUCTION` vì các tích hợp live (Groq, Messenger, Google Sheets), Docker clean build và 3 dữ liệu `pending_verification` hiện ở trạng thái **`NOT VERIFIED`**.

---

## 9. Hướng dẫn bước tiếp theo (cần người dùng phê duyệt/thực hiện)
1. Xác nhận chính thức 3 thông tin DT Food đang `pending_verification` (tên pháp nhân, barcode `DT-YT800`, CTKM `DT-YS70`).
2. Khởi động Docker Desktop và chạy kiểm tra `docker compose build` + `/health`.
3. Cung cấp/xác nhận môi trường Staging để thực hiện controlled live smoke test trên Groq API, Facebook Page thử nghiệm và Google Spreadsheet thử nghiệm.
4. Khi hài lòng với thay đổi local, phê duyệt lệnh `git commit` (và `git push` sau đó).
