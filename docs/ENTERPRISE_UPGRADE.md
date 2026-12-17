# Hướng dẫn Vận hành Local-First & Nâng cấp Doanh nghiệp (`feat/enterprise-optimization`)

## 1. Kiến trúc tổng thể & Luồng dữ liệu

Hệ thống được thiết kế theo nguyên tắc **Local-First (0đ mặc định)**, **Durable-by-Default (SQLite WAL)** và **Provider-Based** để nâng cấp lên hạ tầng/dịch vụ trả phí mà không viết lại nghiệp vụ cốt lõi:

```mermaid
flowchart LR
    Meta["Meta Messenger Webhook (/webhook)"] -->|HMAC SHA-256 raw body| MQ["SQLite messenger_queue (UNIQUE team_id,mid)"]
    MQ -->|Atomic claim + Debounce 3s / Max 8s| Worker["MessengerQueueWorker (per-sender single-flight)"]
    Worker --> Chat["ChatService + Dynamic Prompt"]
    API["REST API (/v1/chat)"] --> Chat
    Chat -->|Optional feature flag OFF| SemCache["SemanticAnswerCache"]
    Chat -->|BM25 + Versioned FAISS + RRF| RAG["RAGService (index_vN + current.json)"]
    Chat -->|Capability-aware + Circuit Breaker| Router["LLMRouter (Groq / OpenAI-compatible)"]
    Chat -->|Confirm order 1-tx| Orders["SQLite orders + order_outbox + close order_drafts"]
    Orders -->|Async OutboxWorker + Lease| Sinks["GoogleSheetOrderSink (MaDonHang) / WebhookOrderSink"]
```

---

## 2. Cài đặt Local-First từ đầu

1. **Chuẩn bị môi trường Python & dependency:**
   - Python 3.12 + `uv sync` (hoặc `.venv\Scripts\pip install -r requirements.txt`).
2. **Cấu hình `.env` từ `.env.example`:**
   - Giữ `DB_PATH=storage/chatbot.db` (tương thích dữ liệu hiện có; `DATABASE_URL` chỉ dùng thay thế nếu không đặt `DB_PATH`, nếu đặt cả hai trỏ 2 nơi khác nhau hệ thống sẽ báo lỗi cấu hình).
   - **Lưu ý tải Embedding Model lần đầu:** Nếu đổi `EMBEDDING_MODEL=intfloat/multilingual-e5-small` (~470 MB), lần chạy đầu cần **Internet và dung lượng đĩa** để tải về cache HuggingFace cục bộ; sau đó mới chạy offline được.
3. **Chạy server:**
   - `uv run uvicorn app.main:app --host 0.0.0.0 --port 8000`
4. **Chạy toàn bộ bộ kiểm thử (offline, 0đ):**
   - `pytest -q` (hoặc `pytest -q -s tests/stress/test_concurrent_senders.py` để xem số liệu tải).

---

## 3. Cấu hình `.env` & Lưu ý Quota dịch vụ ngoài

| Nhóm | Biến quan trọng | Mặc định | Ý nghĩa |
|---|---|---|---|
| DB | `DB_PATH`, `SQLITE_WAL` | `storage/chatbot.db`, `true` | SQLite WAL + `PRAGMA foreign_keys=ON` + migration versioned (`schema_migrations`). |
| LLM | `LLM_PROVIDER`, `LLM_FALLBACK_ENABLED`, `LLM_FALLBACK_MODELS`, `LLM_CIRCUIT_BREAKER_ENABLED`, `LLM_SINGLE_PASS_INFO_RAG` | `groq`, `true`, `""`, `true`, `false` | Capability-aware routing, circuit breaker, giữ mặc định `false` cho single-pass Direct RAG để bảo toàn hành vi cũ. |
| RAG | `EMBEDDING_PROVIDER`, `EMBEDDING_MODEL`, `RAG_CACHE_ENABLED`, `RAG_CACHE_TTL` | `huggingface`, `MiniLM-L12-v2`, `true`, `600` | Versioned FAISS (`index_vN/` + `current.json`) & cache theo `(team_id, knowledge_version, index_version)`. |
| Queue | `MESSENGER_DEBOUNCE_SECONDS`, `MESSENGER_GRACE_PERIOD_SECONDS`, `MESSENGER_MAX_WAIT_SECONDS`, `MESSENGER_MAX_CONCURRENCY` | `3`, `1.5`, `8`, `10` | Debounce/grace tối đa 8s, atomic lease claim, single-flight theo sender. |
| Order | `ORDER_SINK_PROVIDER`, `ORDER_SYNC_ENABLED`, `ORDER_WEBHOOK_URL`, `ORDER_WEBHOOK_SECRET` | `google_sheet`, `true`, `""`, `""` | Hỗ trợ `google_sheet`, `webhook`, `both` qua Transactional Outbox. |
| Cache | `SEMANTIC_CACHE_ENABLED`, `SEMANTIC_CACHE_THRESHOLD` | `false`, `0.92` | **Mặc định TẮT**; chỉ bật sau khi benchmark thực tế. |
| Security | `MAX_REQUEST_BYTES`, `TEAM_RATE_LIMIT_PER_MINUTE`, `LLM_PRICING_JSON` | `1048576`, `120`, `""` | Giới hạn 1MB/request, 120 req/phút/team; `estimated_cost` trả `null` nếu để trống `LLM_PRICING_JSON`. |

> **Lưu ý chi phí & quota:** Chạy local không đồng nghĩa mọi dịch vụ ngoài đều miễn phí vô hạn. Groq Free Tier (RPM/TPM/TPD), Meta Graph API và Google Sheets API đều có giới hạn quota và điều khoản riêng.

---

## 4. Vận hành Worker, Health Check & Xử lý lỗi

- **Health Check:**
  - `GET /health`: Liveness (tiến trình còn sống).
  - `GET /health/ready`: Readiness (SQLite `SELECT 1`, thư mục FAISS, trạng thái `OrderOutboxWorker` & `MessengerQueueWorker`, **không gọi API trả phí**).
  - `GET /health/providers`: Trạng thái & capability của các Provider + Circuit Breaker (**không lộ secret**).
- **Giám sát & Đối soát (yêu cầu Team API Key):**
  - `GET /v1/queue/status`: Số lượng message `pending`/`processing`/`retry`/`completed`/`dead_letter` và độ trễ tin chờ lâu nhất.
  - `GET /v1/metrics?window_hours=24`: `sample_count`, `p50_latency_ms`, `p95_latency_ms`, `error_count`, `fallback_count`, `cache_hits`, `estimated_cost`.
  - `GET /v1/orders` & `GET /v1/orders/{order_id}`: Đối soát đơn nội bộ và trạng thái từng đích trong `order_outbox`.
  - `POST /v1/orders/outbox/{outbox_id}/replay`: Đưa sự kiện `dead_letter` của đúng team về `pending` để thử đồng bộ lại có kiểm soát.

---

## 5. Quản lý API Key & Bảo mật

- **Tương thích ngược:** `APP_API_KEYS` trong `.env` vẫn hoạt động bình thường.
- **Khóa động trong DB (`team_api_keys`):**
  - `POST /v1/auth/keys`: Sinh key ngẫu nhiên entropy cao (`dtk_...`), chỉ trả plaintext **1 lần duy nhất**, DB chỉ lưu SHA-256 `key_hash`.
  - `POST /v1/auth/keys/{id}/rotate` & `DELETE /v1/auth/keys/{id}`: Luân chuyển / thu hồi key tức thì.
- **Bảo vệ dữ liệu:**
  - Webhook Meta xác minh `X-Hub-Signature-256` trên raw body bằng `hmac.compare_digest`.
  - `PIISecretMaskingFilter` tự động che `Bearer`, `gsk_`/`sk-`/`dtk_`, `access_token` và SĐT Việt Nam trong logs.
  - **Tuyệt đối không commit** `.env`, `credentials.json`, `storage/*.db`, `storage/backups/`, `logs/`.

---

## 6. Backup & Restore nhất quán SQLite + FAISS

- **Tạo backup an toàn (`BackupService.create_backup`):**
  - Dùng **SQLite Online Backup API (`sqlite3.Connection.backup`)** nên an toàn ngay cả khi queue/outbox đang ghi.
  - Sao chép đúng phiên bản FAISS được `current.json` trỏ tới, ghi `manifest.json` gồm `schema_version`, `knowledge_version`, `active_index_version`, `created_at` và tự dọn bản cũ theo retention (`keep_last=5`).
- **Restore (`BackupService.restore_backup`):**
  - Phục hồi DB qua Online Backup API vào file tạm, chạy `PRAGMA integrity_check` (phải trả `ok`), kiểm tra `knowledge_version` giữa DB và FAISS; nếu FAISS thiếu hoặc lệch version sẽ **tự động rebuild từ `knowledge_items`**.

---

## 7. Triển khai trên 1 Server & Giới hạn SQLite (Lộ trình nâng cấp Enterprise)

- **Giới hạn bắt buộc của SQLite single-instance:**
  - Kiến trúc SQLite WAL + `messenger_queue` + `order_outbox` hiện tại **chỉ hỗ trợ 1 server/process cục bộ** với tải vừa phải. **Không dùng chung 1 file SQLite local cho nhiều container/server song song.**
- **Khi cần nâng cấp Multi-Instance / Doanh nghiệp:**
  1. **Database:** Chuyển `SQLite` → **PostgreSQL** (bắt buộc viết migration, kiểm thử locking `FOR UPDATE SKIP LOCKED`, transaction isolation — không chỉ đổi `.env`).
  2. **Queue & Rate Limiter:** Chuyển `messenger_queue` & `TeamRateLimiter` sang **Redis** hoặc **RabbitMQ** để chia sẻ giữa nhiều worker node.
  3. **Vector Search:** Khi tri thức vượt ngưỡng RAM/latency của FAISS local, nâng cấp sang **Qdrant / pgvector / Milvus**.
  4. **Paid Providers (chỉ bật khi có ngân sách & nhu cầu):**
     - **LLM:** `LLM_PROVIDER=openai_compatible` + `OPENAI_BASE_URL` + `OPENAI_API_KEY` (hoặc fallback provider).
     - **Embedding:** Cài adapter triển khai `EmbeddingProvider` (chú ý dimension & rebuild `index_vN` mới).
     - **Address:** Triển khai `AddressValidatorProvider` cho Goong / Google Maps / GHN và khai báo rõ 4 capability (`format_validation`, `normalization`, `geocoding`, `serviceability`) — không mặc định chúng thay thế nhau 1-1.
     - **Order ERP/CRM:** Bật `ORDER_SINK_PROVIDER=both` (hoặc `webhook`) với `ORDER_WEBHOOK_URL` + `ORDER_WEBHOOK_SECRET` (đầu nhận phải deduplicate theo header `Idempotency-Key`).

---

## 8. Hướng dẫn Rollback từng giai đoạn (`feat/enterprise-optimization`)

Mỗi giai đoạn là 1 commit độc lập, có thể `git revert <commit>` theo thứ tự ngược lại mà không làm mất dữ liệu bảng cũ:
- **GĐ 7 (Semantic Cache):** Đặt `SEMANTIC_CACHE_ENABLED=false` hoặc `git revert 6b5007d`.
- **GĐ 6 (Security/Ops/Backup):** `git revert 12545d2`.
- **GĐ 5 (Messenger Queue):** `git revert 2fead76`.
- **GĐ 4 (Order Outbox):** `git revert 25a55dd`.
- **GĐ 3 (LLM Router/Idempotency):** `git revert 3017b4f` (hoặc tắt flag `LLM_FALLBACK_ENABLED=false`).
- **GĐ 2 (Versioned FAISS):** `git revert a8720b4` (hoặc `rag_service.rollback_team_index(team_id)`).
- **GĐ 1 (Config/Migrations/Interfaces):** `git revert ca0b47d`.
