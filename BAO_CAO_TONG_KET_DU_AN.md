# BÁO CÁO TỔNG KẾT KỸ THUẬT VÀ TỐI ƯU HÓA DỰ ÁN DT FOOD CHATBOT

**Nhánh làm việc:** `lehai0211` (đã hợp nhất thủ công `hehe/main` commit `67c08ff` trên nền `50f7248`, giữ nguyên `backup/pre-upstream-sync-67c08ff`)  
**Ngày lập báo cáo:** 2026-12-16  
**Phạm vi kiểm tra:** Toàn bộ mã nguồn trong `app/`, `tests/`, `pyproject.toml`, `uv.lock`, `Dockerfile`, `docker-compose.yml`, `render.yaml` và `.env.example`.

---

## MỤC LỤC

- [I. Tổng quan dự án](#i-tổng-quan-dự-án)
- [II. Những chức năng đã triển khai](#ii-những-chức-năng-đã-triển-khai)
- [III. Những nội dung đã tối ưu hóa](#iii-những-nội-dung-đã-tối-ưu-hóa)
- [IV. Kiến trúc và luồng hoạt động](#iv-kiến-trúc-và-luồng-hoạt-động)
- [V. Công nghệ, framework và thư viện](#v-công-nghệ-framework-và-thư-viện)
- [VI. API và dịch vụ bên ngoài](#vi-api-và-dịch-vụ-bên-ngoài)
- [VII. Hệ thống RAG và quản lý tri thức](#vii-hệ-thống-rag-và-quản-lý-tri-thức)
- [VIII. Cơ sở dữ liệu và quản lý dữ liệu](#viii-cơ-sở-dữ-liệu-và-quản-lý-dữ-liệu)
- [IX. Kiểm thử và kết quả](#ix-kiểm-thử-và-kết-quả)
- [X. Những vấn đề còn tồn tại](#x-những-vấn-đề-còn-tồn-tại)
- [XI. Triển khai và vận hành](#xi-triển-khai-và-vận-hành)
- [XII. Đánh giá tổng kết và hướng phát triển](#xii-đánh-giá-tổng-kết-và-hướng-phát-triển)

---

## I. Tổng quan dự án

- **Tên dự án:** DT Food Chatbot (`chat-bot-2` v0.2.0 trong `pyproject.toml`) — Hệ thống trợ lý AI tư vấn khách hàng đa kênh (REST API & Facebook Messenger) cho thương hiệu **DT Food** (Công ty Duy Trang).
- **Mục đích và bài toán cần giải quyết:**
  - Ban đầu, dự án là một chatbot RAG cơ bản trả lời câu hỏi và thu thập thông tin đặt hàng qua Google Sheets, gặp các hạn chế: dễ bịa giá/khuyến mãi khi thiếu dữ liệu, nhầm lẫn sản phẩm gần tên (nguyên liệu thô vs thành phẩm), mất ngữ cảnh ở câu hỏi ngắn nhiều lượt, không có hàng đợi bền vững cho Messenger webhook, dễ ghi trùng đơn hàng/handoff khi retry, và phụ thuộc vào một provider LLM duy nhất.
  - Qua quá trình nâng cấp **Enterprise Optimization (8 giai đoạn)**, **Consultation Optimization (Stage 1–6.9)** và hợp nhất với `upstream/main` (`67c08ff`), hệ thống giải quyết đồng thời hai bài toán:
    1. **Tư vấn chính xác & có kiểm soát:** Chuẩn hóa danh mục sản phẩm/giá/khuyến mãi/xung đột tri thức, tách quyết định tư vấn (`ANSWER` / `ASK_CLARIFICATION` / `PARTIAL_ANSWER` / `HANDOFF`) khỏi việc sinh văn bản của LLM, và kiểm duyệt đầu ra bằng `ResponseGuardrail`.
    2. **Độ tin cậy vận hành local-first & sẵn sàng mở rộng:** Hàng đợi SQLite bền vững cho Messenger, transactional outbox cho đơn hàng, versioned FAISS index + rollback, LLM router có fallback/circuit breaker, cô lập dữ liệu theo `team_id`, và cấu hình triển khai Docker/Render.
- **Đối tượng sử dụng:**
  - Khách hàng của DT Food (qua Facebook Messenger hoặc API `/v1/chat`).
  - Nhân viên tư vấn / vận hành của DT Food (tiếp nhận phiếu `handoff_requests`, `support_escalations` trên Google Sheets, quản lý tri thức, theo dõi đơn hàng & metrics).
  - Quản trị viên kỹ thuật / đội ngũ phát triển.
- **Phạm vi chức năng:** Tư vấn sản phẩm, quy cách, giá bán, khuyến mãi, chính sách bán hàng/giao hàng/đổi trả, FAQ, xác thực SĐT/địa chỉ Việt Nam, ghi nhận đơn hàng qua Outbox, và chuyển tiếp nhân viên có cấu trúc (Handoff + Escalation).
- **Mô tả tổng quan cách tư vấn:** Mọi câu hỏi đi qua tầng hiểu sản phẩm (`ProductUnderstandingService`) + ngữ cảnh hội thoại (`ConversationContextManager`) + truy xuất tri thức hybrid (`RAGService`: FAISS + BM25) → `ResponseDecisionEngine` chốt quyết định dựa trên dữ liệu đã xác minh → nếu cần LLM diễn đạt, `LLMRouter` sinh câu trả lời từ prompt có dữ liệu xác minh → `ResponseGuardrail` kiểm tra giá, khuyến mãi, barcode, tên pháp nhân, cam kết sai trước khi trả về khách hàng.

---

## II. Những chức năng đã triển khai

### 1. Quản lý và truy xuất thông tin sản phẩm
1. **Chức năng:** Lưu trữ danh mục sản phẩm có cấu trúc (SKU, tên, dòng sản phẩm, phân loại `raw_material` / `finished_product`, quy cách, trọng lượng/dung tích, trạng thái xác minh), thuộc tính và alias.
2. **Vấn đề giải quyết:** Tránh việc chatbot chỉ tìm kiếm văn bản rời rạc dẫn đến nhầm lẫn giữa nguyên liệu thô (yến thô/yến tươi nguyên liệu) và thành phẩm (như `DT-YT800` Yến tươi thố 800g).
3. **File / Module:** `app/services/consultation/knowledge_catalog.py` (`KnowledgeCatalogService`), `app/db_migrations.py` (`product_catalog`, `product_attributes`, `product_aliases`).
4. **Công nghệ / Thuật toán:** SQLite chuẩn hóa theo `team_id`, truy vấn đối chiếu SKU/alias/thuộc tính có kiểm tra `verification_status`.
5. **Kết quả:** Dữ liệu sản phẩm được phân loại rõ ràng theo `team_id`; các unit test Stage 1 (`test_stage1_knowledge_catalog.py`) pass đầy đủ.
6. **Giới hạn:** Dữ liệu catalog ban đầu cần được chuẩn hóa/nạp vào SQLite; các sản phẩm chưa có bản ghi catalog chỉ được truy xuất qua RAG văn bản.

### 2. Giá bán, khuyến mãi và chính sách tư vấn
1. **Chức năng:** Quản lý quy tắc giá (`price_rules`), chương trình khuyến mãi (`promotions`) kèm thời hạn hiệu lực (`valid_from`, `valid_to`), và xung đột tri thức (`knowledge_conflicts`).
2. **Vấn đề giải quyết:** Ngăn chatbot báo giá/khuyến mãi hết hạn hoặc tự suy diễn giải quyết các mâu thuẫn chưa được doanh nghiệp xác minh.
3. **File / Module:** `app/services/consultation/knowledge_catalog.py`, `app/db_migrations.py` (`price_rules`, `promotions`, `knowledge_conflicts`).
4. **Công nghệ / Thuật toán:** Đối chiếu thời gian hiệu lực theo UTC và đánh dấu trạng thái `pending_verification` cho các thông tin xung đột.
5. **Kết quả:** Bảo toàn 3 xung đột nghiệp vụ thực tế ở trạng thái `pending_verification` (tên pháp nhân, barcode `DT-YT800`, CTKM `DT-YS70`).
6. **Giới hạn:** Nếu quản trị viên cập nhật giá mới trong tài liệu thô mà chưa đồng bộ bảng `price_rules`, cần quy trình đồng bộ tri thức đi kèm.

### 3. Nhận diện ý định và trích xuất thông tin từ câu hỏi khách hàng
1. **Chức năng:** Trích xuất thực thể (tên sản phẩm, dòng sản phẩm, khối lượng/dung tích, quy cách, đối tượng sử dụng) và khớp alias tiếng Việt có dấu/không dấu, xử lý sai chính tả nhẹ.
2. **Vấn đề giải quyết:** Khách hàng thường hỏi ngắn, gõ không dấu hoặc dùng tên gọi thông thường (ví dụ "yến thố 800g", "sữa yến trẻ em").
3. **File / Module:** `app/services/consultation/product_understanding.py` (`ProductEntityExtractor`, `AliasMatcher`, `ProductUnderstandingService`).
4. **Công nghệ / Thuật toán:** Chuẩn hóa Unicode/ASCII tiếng Việt (`strip_vietnamese_accents`), khớp token, trọng số ưu tiên tín hiệu cụ thể (SKU, bao bì, khối lượng) hơn tín hiệu chung.
5. **Kết quả:** Xử lý chính xác trường hợp `DT-YT800` ("yến tươi thố 800g" không bị loại nhầm là nguyên liệu thô) và phát hiện câu hỏi mơ hồ (`ambiguous`) / thiếu ngữ cảnh (`missing_context`).
6. **Giới hạn:** Dựa trên rule/heuristic và alias đã xác minh; các cách gọi hoàn toàn mới chưa có trong `product_aliases` phụ thuộc vào RAG semantic search.

### 4. Quản lý ngữ cảnh hội thoại
1. **Chức năng:** Lưu và cập nhật trạng thái hội thoại theo `(team_id, user_id, conversation_id)` gồm `current_intent`, `current_topic`, `mentioned_products`, `selected_product`, `pending_questions`, `summary`, có TTL hết hạn (`expires_at`).
2. **Vấn đề giải quyết:** Hiểu câu hỏi nối tiếp thiếu chủ ngữ ("giá bao nhiêu?", "có khuyến mãi không?"), nhận biết đổi chủ đề để không giữ nhầm sản phẩm cũ, và cách ly giữa các khách hàng/team.
3. **File / Module:** `app/services/consultation/context_manager.py` (`ConversationContextManager`), `app/db_migrations.py` (`conversation_contexts`).
4. **Công nghệ / Thuật toán:** Lưu bền vững trong SQLite theo khóa `(team_id, user_id, conversation_id)` có kiểm tra TTL.
5. **Kết quả:** Pass toàn bộ test đa lượt Stage 3 (`test_stage3_conversation_context.py`) và E2E Stage 6.
6. **Giới hạn:** Ngữ cảnh hết hạn sau TTL sẽ được reset để tránh dùng nhầm chủ đề cũ.

### 5. Xây dựng quyết định phản hồi
1. **Chức năng:** Phân loại chiến lược trả lời thành 4 trạng thái: `ANSWER`, `ASK_CLARIFICATION`, `PARTIAL_ANSWER`, `HANDOFF`.
2. **Vấn đề giải quyết:** Tách logic nghiệp vụ (khi nào được trả lời, khi nào phải hỏi lại, khi nào phải chuyển nhân viên) khỏi phần sinh câu chữ của LLM.
3. **File / Module:** `app/services/consultation/decision_engine.py` (`ResponseDecisionEngine`, `DecisionResult`).
4. **Công nghệ / Thuật toán:** Đánh giá kết hợp `ProductUnderstandingResult`, `ConversationContext`, `KnowledgeCatalogService`, tài liệu RAG, xung đột tri thức và dấu hiệu khiếu nại/gặp nhân viên.
5. **Kết quả:** Pass `test_stage4_decision_engine.py` và bộ benchmark 15 nhóm kịch bản Stage 6.
6. **Giới hạn:** Ở chế độ `PARTIAL_ANSWER` khi có xung đột tri thức, hệ thống cung cấp thông tin an toàn và giữ phần xung đột ở trạng thái chờ xác minh.

### 6. Kiểm soát nội dung và hạn chế câu trả lời không có căn cứ
1. **Chức năng:** Kiểm tra câu trả lời cuối cùng của LLM (trên cả 4 nhánh quyết định) đối với: giá bán, phần trăm giảm giá/khuyến mãi chưa xác minh, barcode xung đột, tên pháp nhân xung đột, cam kết sai ("nhân viên đã tiếp nhận", "sẽ gọi ngay"), và từ chối y khoa.
2. **Vấn đề giải quyết:** Chặn tình trạng LLM "tự sáng tạo" giá, khuyến mãi hoặc chọn bừa một giá trị đang xung đột.
3. **File / Module:** `app/services/consultation/response_guardrail.py` (`ResponseGuardrail`, tích hợp qua `ResponseDecisionEngine.validate_llm_reply`).
4. **Công nghệ / Thuật toán:** Trích xuất số tiền, tỷ lệ phần trăm, barcode, tên pháp nhân và đối chiếu với `verified_facts` / `DecisionResult`; nếu vi phạm sẽ thay thế bằng `controlled_fallback_reply`.
5. **Kết quả:** Khắc phục 6 lỗ hổng guardrail phát hiện ở Stage 6.2; pass `test_stage6_3_guardrail.py`.
6. **Giới hạn:** Rule-based guardrail tập trung vào các thực thể số liệu/xung đột/cam kết đã định nghĩa; không thay thế hoàn toàn kiểm duyệt ngữ nghĩa phức tạp ngoài phạm vi quy tắc.

### 7. Chuyển tiếp hội thoại cho nhân viên hỗ trợ (Human Handoff)
1. **Chức năng:** Tạo phiếu hỗ trợ có cấu trúc (`HO-...`) lưu `customer_need`, `related_products_json`, `summary`, `confirmed_info_json`, `open_questions_json`, `reason`, trạng thái (`pending_agent`, `accepted`, `closed`), hỗ trợ idempotency theo `event_id` / từng `mid` trong batch Messenger.
2. **Vấn đề giải quyết:** Giúp nhân viên nắm ngay ngữ cảnh khách hàng mà không cần đọc lại toàn bộ lịch sử, đồng thời tránh tạo phiếu trùng khi webhook retry hoặc tách/gộp batch.
3. **File / Module:** `app/services/consultation/handoff_service.py` (`HandoffService`), `app/db_migrations.py` (`handoff_requests`), `app/schemas.py` (`ChatResponse.handoff_id`).
4. **Công nghệ / Thuật toán:** SQLite transaction + SHA-256 idempotency key trên từng `mid`/event.
5. **Kết quả:** Pass `test_stage5_handoff.py` (kể cả kịch bản lỗi DB và tách/gộp batch Messenger).
6. **Giới hạn:** Chưa có giao diện web dashboard riêng để nhân viên bấm chuyển trạng thái `accepted`/`closed` (hiện thao tác qua service/DB).

### 8. Quản lý yêu cầu hỗ trợ và Escalation
1. **Chức năng:** Phát hiện yêu cầu gặp người thật trực tiếp (Layer 1: `detect_direct_human_request` không cần gọi LLM) và marker `[ESCALATE:complaint|human_request|uncertain]` từ LLM (Layer 2: `parse_escalation_marker`), lưu bảng `support_escalations` (có cooldown chống trùng), đồng thời đồng bộ sang tab Google Sheets (mặc định `"Cần hỗ trợ"`).
2. **Vấn đề giải quyết:** Hợp nhất cơ chế escalation từ `upstream/main` với Stage 5 `HandoffService` sao cho vừa giữ mã `HO-...` (trả về trong `answer` và `ChatResponse.handoff_id`), vừa lưu đầy đủ `support_escalations` và thông báo chuyển nhân viên.
3. **File / Module:** `app/services/escalation_service.py` (`EscalationService`), `app/services/integrations/google_sheet.py` (`append_support_request_to_sheet`), `app/services/chat_service.py`.
4. **Công nghệ / Thuật toán:** Regex/keyword matching + marker parsing + Google Sheets `gspread` (chế độ `RAW`).
5. **Kết quả:** Pass toàn bộ `tests/test_escalation.py` (Layer 1, Layer 2, và Google Sheet failure resilience).
6. **Giới hạn:** Ghi Google Sheet trong `EscalationService` chạy đồng bộ có bắt lỗi (không làm crash chat nếu Sheet lỗi, ghi nhận `sheet_synced=False` và `sheet_error`), chưa có cơ chế retry nền riêng như `order_outbox`.

### 9. Hệ thống RAG và truy xuất tri thức
1. **Chức năng:** Nạp tài liệu (`.txt`, `.md`, `.pdf`, `.docx`, `.xlsx`, FAQ thủ công), chuẩn hóa/chunking, dựng Versioned FAISS index kết hợp BM25 hybrid retrieval, sửa lỗi chính tả truy vấn theo từ vựng của team, và cache kết quả RAG.
2. **Vấn đề giải quyết:** Tránh hỏng hoặc ghi đè index tốt khi rebuild lỗi giữa chừng, giữ khả năng rollback, và hỗ trợ tìm kiếm tiếng Việt cả có dấu lẫn không dấu.
3. **File / Module:** `app/services/rag_service.py` (`RAGService`), `app/services/knowledge_service.py` (`KnowledgeService`), `app/services/embeddings.py`, `app/services/providers/embedding.py`.
4. **Công nghệ / Thuật toán:** FAISS (`IndexFlatL2` qua `langchain_community.vectorstores.FAISS`), `_BM25Corpus` thuần Python, `_E5PrefixEmbeddings`, `OrderedDict` LRU+TTL cache.
5. **Kết quả:** Pass `test_rag_versioned_index.py`, `test_rag_quality_vi.py`, `test_knowledge_api.py`, `test_rag_and_integrations.py`.
6. **Giới hạn:** `faiss-cpu`, `langchain-community`, `langchain-huggingface`, `sentence-transformers` hiện đang cài trong `.venv` nhưng chưa được khai báo lại trong `pyproject.toml`/`uv.lock` sau khi hợp nhất `upstream/main` (cần đồng bộ lại file cấu hình dependency trước khi build Docker mới).

### 10. Tích hợp các dịch vụ bên ngoài
1. **Chức năng:** Kết nối LLM (Groq / OpenAI-compatible), Embedding (Local HuggingFace / Gemini REST / OpenAI-compatible / HF Inference Router), Facebook Messenger Webhook & Graph API, Google Sheets (Đơn hàng + Hỗ trợ), và Webhook Order Sink.
2. **Vấn đề giải quyết:** Tách giao diện Provider để thay thế nhà cung cấp không sửa core logic, hỗ trợ xác thực HMAC và chịu lỗi mạng/rate limit.
3. **File / Module:** `app/services/llm_router.py`, `app/services/embeddings.py`, `app/services/integrations/messenger.py`, `app/services/integrations/google_sheet.py`, `app/services/orders/order_outbox.py`, `app/services/providers/`.
4. **Công nghệ / Thuật toán:** LangChain chat models, `httpx`, `requests.Session` thread-local, `gspread`, HMAC-SHA256, Transactional Outbox.
5. **Kết quả:** Kiểm thử đầy đủ bằng mock và test tự động (HTTP mocks, fake gspread, fake LLM).
6. **Giới hạn:** Các kết nối live thật (Groq, Messenger Graph API, Google Sheets thật) chưa được xác minh trong phiên kiểm thử local hiện tại.

### 11. Logging, đánh giá và giám sát chất lượng phản hồi
1. **Chức năng:** Ghi log cấu trúc có che giấu PII/secret (`app/core/logging.py`), thu thập metrics vào bảng `chat_metrics` (`app/services/metrics_service.py`), endpoint `/health`, `/health/ready`, `/health/providers`, `/v1/metrics`, `/v1/queue/status`, và bộ đánh giá tự động Stage 6 (`app/services/consultation/evaluation/`).
2. **Vấn đề giải quyết:** Phát hiện sớm sự cố provider, theo dõi fallback rate, queue depth, outbox dead-letter và đo chất lượng tư vấn trên bộ kịch bản chuẩn.
3. **File / Module:** `app/core/logging.py`, `app/services/metrics_service.py`, `app/routers/health.py`, `app/routers/ops.py`, `app/services/consultation/evaluation/`.
4. **Công nghệ / Thuật toán:** Python `logging` + regex redaction filter, SQLite aggregation queries, bộ runner đánh giá deterministic & readiness suite.
5. **Kết quả:** Pass `test_security_and_isolation.py`, `test_post_merge_maintenance.py`, `test_stage6_evaluation_and_e2e.py`.
6. **Giới hạn:** Metrics lưu trên SQLite single-instance; chưa có dashboard trực quan (Grafana/Prometheus) tích hợp sẵn.

---

## III. Những nội dung đã tối ưu hóa

| Tiêu chí | Trước tối ưu hóa (trạng thái ban đầu) | Sau tối ưu hóa (hiện trạng trong code & test) | Bằng chứng xác nhận |
| :--- | :--- | :--- | :--- |
| **Khả năng hiểu câu hỏi khách hàng** | Phụ thuộc hoàn toàn vào từ khóa/RAG chung, dễ nhầm nguyên liệu thô và thành phẩm. | Trích xuất thực thể, khớp alias tiếng Việt có/không dấu, ưu tiên tín hiệu cụ thể (SKU/bao bì/khối lượng) qua `ProductUnderstandingService`. | `tests/unit/test_stage2_product_understanding.py`, `tests/evaluation/test_stage6_1_remediation.py` |
| **Độ chính xác khi truy xuất thông tin** | Truy xuất văn bản phẳng, dễ bỏ sót câu hỏi không dấu hoặc sai chính tả. | Hybrid FAISS + BM25, sửa lỗi chính tả theo từ vựng team, tách E5 `passage:`/`query:` prefix, kết hợp bảng `KnowledgeCatalogService` có kiểm tra hiệu lực. | `tests/integration/test_rag_quality_vi.py`, `tests/unit/test_rag_versioned_index.py` |
| **Khả năng duy trì ngữ cảnh** | Chỉ dựa vào `chat_messages` thô, câu hỏi ngắn dễ mất chủ ngữ hoặc lẫn sản phẩm cũ khi đổi chủ đề. | `ConversationContextManager` lưu `current_topic`, `selected_product`, `mentioned_products`, `pending_questions` có TTL trong bảng `conversation_contexts`. | `tests/integration/test_stage3_conversation_context.py` |
| **Chất lượng và tính nhất quán câu trả lời** | LLM tự do quyết định nội dung, có thể tự bịa giá hoặc lặp lời chào/tự giới thiệu. | `ResponseDecisionEngine` + `ResponseGuardrail` kiểm duyệt giá, khuyến mãi, barcode/pháp nhân xung đột; `_compose_modular_prompt` & `_strip_redundant_greeting_prefix` kiểm soát chào hỏi lượt đầu. | `tests/unit/test_stage4_decision_engine.py`, `tests/evaluation/test_stage6_3_guardrail.py`, `tests/test_chat_api.py` |
| **Khả năng xử lý câu hỏi không có dữ liệu** | Dễ suy đoán hoặc bịa thông tin. | Trả `PARTIAL_ANSWER` / `ASK_CLARIFICATION` hoặc `HANDOFF` kèm thông báo an toàn; giữ 3 xung đột ở trạng thái `pending_verification`. | `tests/evaluation/test_stage6_evaluation_and_e2e.py` |
| **Cơ chế chuyển tiếp nhân viên** | Chỉ trả lời text tĩnh, không có phiếu có cấu trúc hay chống trùng. | Tạo phiếu `HO-...` trong `handoff_requests` (idempotent theo `event_id`/`mid`) + đồng bộ `support_escalations` (Sheet + cooldown) và trả `handoff_id` trong `ChatResponse`. | `tests/integration/test_stage5_handoff.py`, `tests/test_escalation.py` |
| **Hiệu năng tìm kiếm tri thức** | Tải model/embedding lại hoặc truy vấn lặp tốn chi phí. | Warm-up khi khởi động (`WARMUP_ON_STARTUP`), RAG query cache (LRU+TTL theo `team_id`, `knowledge_version`, `index_version`), và `SemanticAnswerCache` (mặc định OFF, bật qua feature flag). | `tests/unit/test_rag_versioned_index.py`, `tests/unit/test_semantic_cache.py` |
| **Khả năng cập nhật và khôi phục chỉ mục** | Ghi đè trực tiếp thư mục FAISS; lỗi giữa chừng làm mất index đang chạy. | Build vào `staging_vN_*`, xác minh vector count/dimension/probe search, atomic switch `current.json`, hỗ trợ `rollback_team_index()`, và `BackupService` backup/restore nhất quán SQLite + FAISS. | `tests/unit/test_rag_versioned_index.py`, `tests/integration/test_backup_restore.py` |
| **Khả năng bảo trì, mở rộng và triển khai** | Logic gắn chặt một provider và chạy đơn lẻ. | Tách interface `providers/` (LLM, Embedding, OrderSink, Address), bổ sung `Dockerfile`, `docker-compose.yml` (Cloudflare Tunnel), `render.yaml`, và `embeddings.py` cho Gemini/HF/OpenAI-compatible. | `app/services/providers/`, `Dockerfile`, `docker-compose.yml`, `render.yaml` |
| **Độ tin cậy của hệ thống** | Xử lý webhook/đơn hàng trong RAM, dễ mất khi restart hoặc lỗi 429 từ Groq. | `MessengerQueue` bền vững trên SQLite (dedup `(team_id, mid)`, debounce/watermark, lease recovery), `OrderOutbox` atomic transaction + retry/dead-letter, `LLMRouter` phân loại lỗi 400/413/429 + circuit breaker, `tool_executions` idempotency. | `tests/integration/test_messenger_queue_concurrency.py`, `tests/integration/test_order_outbox.py`, `tests/unit/test_llm_router.py`, `tests/stress/test_concurrent_senders.py` |

---

## IV. Kiến trúc và luồng hoạt động

### 1. Kiến trúc tổng thể

```mermaid
flowchart TB
    User["Khach hang (Messenger / REST Client)"] --> API["FastAPI App (app/main.py)"]
    API --> Auth["Auth & Security Middleware (app/auth.py, app/core/security.py)"]
    API --> Webhook["Messenger Webhook (/webhook)"]
    Webhook --> MQ["SQLite MessengerQueue + Debounce/Watermark"]
    MQ --> Worker["MessengerQueueWorker + Dispatcher"]
    Worker --> ChatSvc["ChatService (app/services/chat_service.py)"]
    API --> ChatRouter["POST /v1/chat (app/routers/chat.py)"]
    ChatRouter --> ChatSvc

    ChatSvc --> Esc["EscalationService + HandoffService"]
    ChatSvc --> PU["ProductUnderstandingService"]
    ChatSvc --> CM["ConversationContextManager"]
    ChatSvc --> RAG["RAGService (Versioned FAISS + BM25)"]
    ChatSvc --> DE["ResponseDecisionEngine"]
    ChatSvc --> Cache["SemanticAnswerCache (Feature-flagged)"]
    ChatSvc --> Router["LLMRouter (Fallback + Circuit Breaker)"]
    Router --> LLM["Groq / OpenAI-compatible LLM"]
    ChatSvc --> Guard["ResponseGuardrail"]
    ChatSvc --> OrderSvc["OrderService + OrderDraft + OrderOutbox"]
    OrderSvc --> Sinks["GoogleSheetOrderSink / WebhookOrderSink"]
    Esc --> SheetSup["Google Sheets (Support Tab)"]
    ChatSvc --> DB["SQLite Database (app/db.py)"]
```

### 2. Luồng xử lý một tin nhắn trong mã nguồn thực tế (`ChatService.chat`)

1. **Khách hàng gửi tin nhắn:** Qua Messenger hoặc `POST /v1/chat`.
2. **Webhook tiếp nhận & xác thực (nếu từ Messenger):** `app/main.py` (`POST /webhook`) xác minh chữ ký HMAC-SHA256 trên raw request body (`verify_messenger_signature`), lưu vào `messenger_queue` chống trùng theo `(team_id, mid)`, gom batch theo debounce (3s) / watermark (1.5s) / max wait (8s) và cấp lease xử lý tuần tự theo từng sender (`app/services/queue/worker.py`, `dispatcher.py`).
3. **Xác thực request & giới hạn (nếu qua REST API):** `security_guard_middleware` kiểm tra kích thước body, rate limit theo `team_id`, và `resolve_auth_context` xác thực API key SHA-256 / `APP_API_KEYS`.
4. **Kiểm tra Fast-path chuyển nhân viên trực tiếp (Layer 1):** `detect_direct_human_request(clean_question)` → nếu khớp, tạo phiếu `handoff_requests` (`HO-...`), ghi `support_escalations`, lưu lịch sử và trả về ngay không gọi LLM.
5. **Nạp lịch sử, Small-talk & Semantic Cache:** Kiểm tra `recent_rows`, xử lý small-talk fast-path (khi không có ý định đặt hàng), kiểm tra `SemanticAnswerCache` (chỉ chạy khi bật flag và không phải câu hỏi đơn hàng/SĐT/có ngữ cảnh).
6. **Phân tích nội dung, trích xuất thực thể & ngữ cảnh:** `ProductUnderstandingService.understand()` trích xuất thực thể/alias; `ConversationContextManager` nạp và cập nhật chủ đề, sản phẩm đang chọn.
7. **Truy xuất dữ liệu / RAG:** `RAGService.search()` sửa lỗi chính tả truy vấn theo từ vựng team, kiểm tra RAG cache, truy vấn Versioned FAISS + BM25 (hoặc BM25 fallback có kiểm soát nếu embedding lỗi tạm thời).
8. **Bộ quyết định phản hồi:** `ResponseDecisionEngine.decide()` quyết định `ANSWER`, `ASK_CLARIFICATION`, `PARTIAL_ANSWER` hoặc `HANDOFF`. Nếu là `HANDOFF`, hệ thống tạo phiếu `HO-...` qua `HandoffService`, ghi `EscalationService`, đảm bảo câu trả lời an toàn và trả về ngay.
9. **Gọi LLM (hoặc Direct RAG) & xử lý công cụ:** Tạo `grounded_prompt` chứa dữ liệu đã xác minh + quyết định tư vấn; gọi `LLMRouter` (hỗ trợ tool calling `search_team_knowledge`, `validate_order_info`, `create_order` qua `tool_executions` idempotency, hoặc single-pass Direct RAG).
10. **Kiểm tra Escalation Marker & Guardrails:** `parse_escalation_marker()` tách `[ESCALATE:...]` nếu có để ghi `support_escalations`; `ResponseDecisionEngine.validate_llm_reply()` (`ResponseGuardrail`) kiểm duyệt toàn bộ đầu ra cuối cùng.
11. **Ghi nhận dữ liệu & Metrics:** Lưu `chat_messages`, cập nhật `SemanticAnswerCache` (nếu hợp lệ), ghi `chat_metrics`, và trả `ChatResponse` (hoặc gửi trả qua Messenger Graph API).

### 3. Luồng truy xuất RAG (`RAGService.search`)

```mermaid
flowchart LR
    Q["Query"] --> Spell["_correct_query (Team Vocabulary)"]
    Spell --> Load{"Index trong RAM?"}
    Load -- "Chua" --> Disk{"Co current.json / index_vN?"}
    Disk -- "Co" --> LoadFS["FAISS.load_local + kiem tra meta.json"]
    Disk -- "Khong" --> Lazy["Lazy _rebuild_team_index_unlocked"]
    Lazy -- "Thanh cong" --> CacheCheck
    Lazy -- "Loi embedding" --> BM25Only["Canh bao & dung BM25 cho luot nay"]
    Load -- "Co" --> CacheCheck{"RAG LRU+TTL Cache Hit?"}
    LoadFS --> CacheCheck
    CacheCheck -- "Hit" --> Ret["Tra ve Documents"]
    CacheCheck -- "Miss" --> Vec["_vector_candidates (FAISS L2)"]
    Vec -- "Loi embed_query" --> BM25["_bm25_search (Pure Python)"]
    Vec -- "OK" --> Merge["Ket hop Lexical BM25 + Semantic FAISS + Rerank"]
    BM25Only --> Merge
    BM25 --> Merge
    Merge --> SaveCache["Luu RAG Cache theo (team, kv, iv)"] --> Ret
```

### 4. Luồng Human Handoff và Escalation

```mermaid
flowchart TD
    Msg["Tin nhan khach hang"] --> L1{"detect_direct_human_request?"}
    L1 -- "Co" --> HO1["HandoffService.create_handoff (HO-...)"]
    HO1 --> Esc1["EscalationService.record_escalation"]
    Esc1 --> Ret1["Tra ChatResponse(escalated=True, handoff_id=HO-...)"]
    L1 -- "Khong" --> DE{"DecisionEngine == HANDOFF?"}
    DE -- "Co" --> HO2["HandoffService.create_handoff (HO-...)"]
    HO2 --> Esc2["EscalationService.record_escalation"]
    Esc2 --> Guard2["ResponseGuardrail + ensure_escalation_notice"]
    Guard2 --> Ret2["Tra ChatResponse(escalated=True, handoff_id=HO-...)"]
    DE -- "Khong" --> LLM["LLM Router"]
    LLM --> L2{"parse_escalation_marker [ESCALATE:...]?"}
    L2 -- "Co" --> Esc3["EscalationService.record_escalation + ensure_escalation_notice"]
    Esc3 --> Sheet["append_support_request_to_sheet (try/except)"]
```

---

## V. Công nghệ, framework và thư viện

Bảng dưới đây đối chiếu **chính xác** giữa `pyproject.toml`, `uv.lock`, môi trường `.venv` thực tế và mức độ sử dụng trong `app/`:

| Tên công nghệ / Thư viện | Phiên bản trong `uv.lock` | Phiên bản trong `.venv` | Vai trò & Trạng thái sử dụng thực tế trong code | Module / File sử dụng chính | Lý do sử dụng |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Python** | `>=3.12` | `3.12` | Ngôn ngữ nền tảng (đang chạy thực tế) | Toàn bộ `app/`, `tests/` | Hỗ trợ typing hiện đại, `sqlite3`, `tomllib`, `zipfile`. |
| **FastAPI** | `0.166.0` | `0.166.0` | Web framework & REST API (đang gọi trực tiếp) | `app/main.py`, `app/routers/*.py` | Hiệu năng cao, validation tự động với Pydantic, OpenAPI docs. |
| **Uvicorn** | `0.56.0` | `0.56.0` | ASGI server (đang cấu hình chạy) | `Dockerfile`, chạy local | Phục vụ FastAPI ổn định trên local và container. |
| **Pydantic / pydantic-settings** | `2.14.4` / `2.16.4` | `2.14.4` / `2.16.4` | Schema & cấu hình `.env` (đang gọi trực tiếp) | `app/schemas.py`, `app/config.py` | Ép kiểu và validate cấu hình startup an toàn. |
| **SQLite (`sqlite3`)** | Built-in Python | Built-in Python | CSDL quan hệ chính (đang gọi trực tiếp) | `app/db.py`, `app/db_migrations.py` | Local-first, WAL mode, không tốn chi phí hạ tầng. |
| **SQLAlchemy** | Không có | `2.1.10` | **Đã cài gián tiếp trong `.venv`, KHÔNG gọi trong code** | Không có trong `app/` | Có trong `.venv` do phụ thuộc bắc cầu, dự án dùng `sqlite3` thuần. |
| **LangChain (`langchain`, `core`, `text-splitters`)** | `1.5.3` / `1.9.2` / `1.2.0` | Đã cài | Orchestration agent, tool calling, chunking (đang gọi trực tiếp) | `app/services/chat_service.py`, `rag_service.py`, `llm_router.py` | Chuẩn hóa message, tool calling và cắt đoạn văn bản. |
| **LangChain Groq (`langchain-groq`)** | `1.2.1` | `1.2.1` | Client gọi Groq LLM API (đang gọi trực tiếp) | `app/services/llm_router.py`, `chat_service.py` | Kết nối mô hình Groq (`qwen/qwen3.8-27b`, v.v.). |
| **LangChain OpenAI (`langchain-openai`)** | `1.8.8` | `1.8.8` | Client gọi OpenAI-compatible LLM & Embeddings (đang gọi trực tiếp) | `app/services/llm_router.py`, `app/services/embeddings.py` | Cho phép mở rộng/fallback sang nhà cung cấp tương thích OpenAI. |
| **FAISS (`faiss-cpu`)** | Không có trong `uv.lock` | `1.16.1` | Vector index (đang gọi trực tiếp qua `langchain-community`) | `app/services/rag_service.py` | Tìm kiếm vector cục bộ nhanh, hỗ trợ versioned index trên ổ đĩa. |
| **langchain-community / langchain-huggingface / sentence-transformers** | Không có trong `uv.lock` | `0.4.2` / `1.3.0` / `6.3.0` | Vectorstore wrapper & local embedding (đang gọi trực tiếp) | `app/services/rag_service.py`, `app/services/providers/embedding.py` | Nạp `FAISS` và mô hình embedding local (`MiniLM` / `E5`). |
| **BM25 (`_BM25Corpus`)** | Không dùng `rank-bm25` | Tự cài đặt | Tìm kiếm lexical & fallback (thuần Python trong code) | `app/services/rag_service.py` | Không phụ thuộc thư viện ngoài, hỗ trợ tiếng Việt có/không dấu. |
| **gspread / google-auth** | `6.2.1` / `2.63.4` | Đã cài | Tích hợp Google Sheets API (đang gọi trực tiếp) | `app/services/integrations/google_sheet.py` | Ghi đơn hàng và yêu cầu hỗ trợ sang Google Sheets. |
| **httpx / requests** | `0.29.0` / `2.34.2` | Đã cài | HTTP client (đang gọi trực tiếp) | `app/services/embeddings.py`, `messenger.py`, `google_sheet.py` | Gọi Gemini/HF REST embeddings, Messenger Graph API, Order Webhook. |
| **openpyxl / pypdf** | `3.1.5` / `7.3.1` | Đã cài | Đọc file Excel và PDF (đang gọi trực tiếp) | `app/services/knowledge_service.py` | Nạp tri thức từ `.xlsx` và `.pdf` (`.docx` dùng `zipfile` + `xml` built-in). |
| **python-dotenv** | `1.0.1` (pyproject) | `1.2.4` | Nạp biến môi trường (qua `pydantic-settings` / `dotenv`) | `app/config.py` | Đọc cấu hình `.env` khi chạy local. |
| **Pytest** | `9.2.0` | `9.2.0` | Framework kiểm thử tự động (đang dùng) | Toàn bộ `tests/` | Chạy 136 unit, integration, evaluation và stress test. |
| **Docker / Docker Compose / Render** | Hạ tầng | — | Đóng gói & cấu hình triển khai | `Dockerfile`, `docker-compose.yml`, `render.yaml` | Chạy container local (kèm `cloudflared`) hoặc deploy lên Render. |

> **Lưu ý kỹ thuật:** Sau khi hợp nhất `upstream/main` (`67c08ff`), `pyproject.toml` và `uv.lock` hiện chưa liệt kê `faiss-cpu`, `langchain-community`, `langchain-huggingface`, `sentence-transformers`, dù `.venv` hiện tại đang cài sẵn và `app/services/rag_service.py` đang import trực tiếp các thư viện này.

---

## VI. API và dịch vụ bên ngoài

### 1. Bảng tổng hợp API và dịch vụ

| Tên API / Dịch vụ | Nhà cung cấp | Mục đích sử dụng | Endpoint / SDK | Phương thức | File gọi API | Biến môi trường liên quan | Trạng thái tích hợp |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **Groq Chat Completions API** | Groq | Sinh câu trả lời tư vấn & tool calling | SDK `langchain_groq.ChatGroq` | HTTPS (SDK) | `app/services/llm_router.py`, `app/services/chat_service.py` | `LLM_PROVIDER`, `GROQ_API_KEY`, `GROQ_MODEL`, `GROQ_TEMPERATURE`, `GROQ_MAX_TOKENS` | Đã triển khai trong mã nguồn; đã kiểm thử bằng fake/mock LLM; **chưa xác minh request live thật trong đợt kiểm thử này**. |
| **OpenAI-Compatible Chat & Embeddings** | OpenAI / Provider tương thích | LLM fallback / Embedding thay thế | SDK `langchain_openai.ChatOpenAI`, `OpenAIEmbeddings` | HTTPS (SDK) | `app/services/llm_router.py`, `app/services/embeddings.py` | `LLM_API_KEY`, `OPENAI_API_KEY`, `LLM_BASE_URL`, `EMBEDDING_API_KEY`, `EMBEDDING_BASE_URL` | Đã triển khai trong mã nguồn; kiểm thử fallback bằng mock; **chưa xác minh API thật**. |
| **Gemini Embedding API** | Google | Tạo vector embedding qua REST | `https://generativelanguage.googleapis.com/v1beta/models/{model}:batchEmbedContents` & `:embedContent` | `POST` (`httpx`) | `app/services/embeddings.py` (`GeminiRestEmbeddings`) | `EMBEDDING_PROVIDER`, `GEMINI_API_KEY`, `EMBEDDING_API_KEY`, `EMBEDDING_MODEL` | Đã triển khai trong mã nguồn; **chưa xác minh bằng API thật**. |
| **HuggingFace Inference Router** | HuggingFace | Tạo embedding từ xa khi cấu hình HF token | `https://router.huggingface.co/hf-inference/models/{model}` | `POST` (`httpx`) | `app/services/embeddings.py` (`HuggingFaceInferenceEmbeddings`) | `EMBEDDING_PROVIDER`, `HF_TOKEN`, `EMBEDDING_API_KEY`, `EMBEDDING_MODEL` | Đã triển khai trong mã nguồn; **chưa xác minh bằng API thật** (local dùng `HuggingFaceEmbeddings` offline). |
| **Messenger Platform Graph API** | Meta / Facebook | Gửi tin nhắn phản hồi tới khách hàng | `https://graph.facebook.com/v21.0/me/messages` | `POST` (`requests.Session`) | `app/services/integrations/messenger.py` (`MessengerClient`) | `ENABLE_MESSENGER`, `MESSENGER_PAGE_ACCESS_TOKEN` | Đã triển khai trong mã nguồn; đã kiểm thử bằng mock; **chưa xác minh live trên Page thật**. |
| **Messenger Webhook (Inbound)** | Meta / Facebook gọi vào FastAPI | Xác minh webhook & nhận tin nhắn đến | `GET /webhook`, `POST /webhook` | `GET`, `POST` (HMAC-SHA256) | `app/main.py`, `app/services/integrations/messenger.py` | `ENABLE_MESSENGER`, `MESSENGER_VERIFY_TOKEN`, `MESSENGER_APP_SECRET` | Đã triển khai & kiểm thử HMAC/queue bằng `TestClient`; **chưa xác minh live từ Meta**. |
| **Google Sheets API** | Google | Ghi đơn hàng (`DonHang`) & phiếu hỗ trợ (`Cần hỗ trợ`) | SDK `gspread` + `google.oauth2.service_account` | HTTPS (SDK) | `app/services/integrations/google_sheet.py` | `ENABLE_GOOGLE_SHEET`, `GOOGLE_SHEET_ID`, `GOOGLE_CREDENTIALS_PATH`, `GOOGLE_CREDENTIALS_JSON`, `GOOGLE_SHEET_NAME`, `GOOGLE_SUPPORT_SHEET_NAME` | Đã triển khai trong mã nguồn; đã kiểm thử bằng `FakeGSpreadClient`; **chưa xác minh ghi Sheet thật**. |
| **Order Webhook Sink** | Hệ thống ngoài (tùy chọn) | Đẩy đơn hàng từ `order_outbox` qua HTTP | URL cấu hình trong `ORDER_WEBHOOK_URL` | `POST` (`requests`, kèm `Idempotency-Key`, `X-Webhook-Signature`) | `app/services/integrations/google_sheet.py` (`WebhookOrderSink`) | `ORDER_SINK_PROVIDER`, `ORDER_WEBHOOK_URL`, `ORDER_WEBHOOK_SECRET` | Đã triển khai & kiểm thử bằng HTTP mock; **chưa xác minh endpoint thật**. |

### 2. Các API nội bộ của FastAPI
- **Health (`app/routers/health.py`):** `GET /`, `GET /health`, `GET /health/ready`, `GET /health/providers`.
- **Chat (`app/routers/chat.py`):** `POST /v1/chat`, `GET /v1/conversations/{conversation_id}`.
- **Knowledge (`app/routers/knowledge.py`):** `GET /v1/knowledge`, `POST /v1/knowledge`, `POST /v1/knowledge/reindex`, `GET /v1/knowledge/{knowledge_id}`, `PUT /v1/knowledge/{knowledge_id}`, `DELETE /v1/knowledge/{knowledge_id}`.
- **Operations (`app/routers/ops.py`):** `GET /v1/queue/status`, `GET /v1/metrics`, `GET /v1/orders`, `GET /v1/orders/{order_id}`, `POST /v1/orders/outbox/{outbox_id}/replay`, `GET /v1/auth/keys`, `POST /v1/auth/keys`, `DELETE /v1/auth/keys/{key_id}`, `POST /v1/auth/keys/{key_id}/rotate`.

---

## VII. Hệ thống RAG và quản lý tri thức

- **Quy trình nạp dữ liệu (`app/services/knowledge_service.py`):** Hỗ trợ tạo/cập nhật/xóa item qua API hoặc seed từ thư mục `data/` (`SEED_ON_STARTUP`), trích xuất văn bản từ `.txt`, `.md`, `.pdf` (`pypdf`), `.docx` (`zipfile` + `xml.etree.ElementTree`, đọc cả đoạn văn lẫn bảng biểu) và `.xlsx` (`openpyxl`, nạp theo từng dòng). Mỗi thao tác thay đổi tri thức làm tăng `knowledge_version` của team trong `team_state` và vô hiệu hóa cache của đúng team đó.
- **Chia đoạn tài liệu (`app/services/rag_service.py`):** Dùng `RecursiveCharacterTextSplitter` với `chunk_size=1000, chunk_overlap=150` cho tài liệu thường và `chunk_size=1200, chunk_overlap=150` cho `faq`.
- **Tạo Embedding:** Hỗ trợ `HuggingFaceEmbeddingProvider` (local `sentence-transformers`), `GeminiRestEmbeddings`, `HuggingFaceInferenceEmbeddings` và `OpenAIEmbeddings`. Với mô hình E5 (`"e5"` trong tên model), `_E5PrefixEmbeddings` tự động gắn tiền tố `"passage: "` khi dựng index và `"query: "` khi tìm kiếm.
- **Lưu trữ Vector & Tìm kiếm FAISS + BM25:** Lưu mỗi team tại `storage/faiss/<team_id>/index_v<N>/` gồm `index.faiss`, `index.pkl`, `meta.json`. Khi `search()` chạy, `_vector_candidates` tìm kiếm L2 trên FAISS và `_bm25_search` chấm điểm lexical theo từ khóa có dấu + không dấu + từ đồng nghĩa tiếng Việt (`_VI_SYNONYMS`).
- **Cơ chế BM25 fallback có kiểm soát:**
  - Nếu **không cấu hình embeddings** (`embeddings is None`), `rebuild_team_index()` chạy chế độ BM25-only mà không phá hủy index cũ.
  - Nếu **lỗi embedding xảy ra khi gọi `rebuild_team_index()`**, hàm dọn dẹp thư mục `staging_vN_*`, **giữ nguyên** `current.json`/`index_vN` đang hoạt động và **re-raise exception** (không âm thầm nuốt lỗi).
  - Nếu **lỗi embedding tạm thời xảy ra trong `search()`** (khi lazy rebuild hoặc `embed_query`), `search()` ghi log cảnh báo và fallback có kiểm soát sang BM25 để hội thoại không bị gián đoạn.
- **Metadata, Versioning, Atomic Switch & Rollback (`_rebuild_team_index_unlocked`, `rollback_team_index`):**
  1. Dựng FAISS mới vào thư mục tạm `staging_v<N>_<uuid>`.
  2. Kiểm tra `ntotal == len(chunks)`, `dim > 0`, khớp `dimension` với provider.
  3. Ghi `meta.json` (`provider`, `model`, `dimension`, `knowledge_version`, `index_version`, `vector_count`, `created_at`).
  4. Tải lại bằng `FAISS.load_local` và chạy `similarity_search_with_score_by_vector([0.0] * actual_dim, k=1)` để xác minh index đọc được trước khi chuyển.
  5. Chuyển `staging_vN` → `index_vN` và ghi `current.json` nguyên tử (`_atomic_write_json`: write temp + `os.replace`) lưu `active_version` và `previous_version`, giữ lại bản trước để `rollback_team_index(team_id)` có thể khôi phục tức thời, đồng thời dọn các phiên bản cũ hơn.

---

## VIII. Cơ sở dữ liệu và quản lý dữ liệu

- **Loại cơ sở dữ liệu:** SQLite (`sqlite3`, bật `WAL` mode và `foreign_keys=ON`), file mặc định `storage/chatbot.db`.
- **Quá trình khởi tạo & Migration:** `app/db.py` khởi tạo 3 bảng lõi (`knowledge_items`, `chat_messages`, `support_escalations`) và gọi `run_migrations()` trong `app/db_migrations.py` để áp dụng các migration `001` đến `004` (theo dõi qua `schema_migrations`):
  - **Migration `001`:** `team_state`, `order_drafts`, `orders`, `order_outbox`, `tool_executions`, `messenger_queue`, `chat_metrics`, `team_api_keys`.
  - **Migration `002`:** `product_catalog`, `product_attributes`, `product_aliases`, `price_rules`, `promotions`, `knowledge_conflicts`.
  - **Migration `003`:** `conversation_contexts`.
  - **Migration `004`:** `handoff_requests` (và cập nhật schema idempotency liên quan).
- **Cách lưu dữ liệu chính:**
  - Lịch sử hội thoại: `chat_messages` phân vùng theo `(team_id, user_id, conversation_id)`, có TTL đọc lịch sử (`chat_history_ttl_hours`).
  - Chuyển tiếp nhân viên: `handoff_requests` (`id` dạng `HO-YYYYMMDD-...`, `idempotency_key`, `event_ids_json`, `status`: `pending_agent`/`accepted`/`closed`).
  - Escalation: `support_escalations` (`reason`: `human_request`/`complaint`/`uncertain`, `channel`: `Messenger`/`API`, `sheet_synced`, `sheet_error`).

```mermaid
erDiagram
    team_state ||--o{ knowledge_items : "tracks version"
    team_state ||--o{ product_catalog : "scopes team"
    product_catalog ||--o{ product_attributes : "has"
    product_catalog ||--o{ product_aliases : "has"
    product_catalog ||--o{ price_rules : "priced by"
    product_catalog ||--o{ promotions : "applies"
    chat_messages }o--|| conversation_contexts : "same conv"
    handoff_requests }o--|| team_state : "belongs to"
    support_escalations }o--|| team_state : "belongs to"
    orders ||--o{ order_outbox : "dispatches"
    order_drafts }o--|| orders : "confirms into"
    messenger_queue }o--|| team_state : "queued for"
    tool_executions }o--|| team_state : "idempotent key"
    team_api_keys }o--|| team_state : "authenticates"
    chat_metrics }o--|| team_state : "records"
```

---

## IX. Kiểm thử và kết quả

- **Kết quả chạy toàn bộ test suite (`pytest -q --tb=short`) gần nhất (đã xác minh sau chỉnh sửa cuối cùng):**
  - **Tổng số test:** `136` (trên 27 file trong `tests/`).
  - **Passed:** `136`.
  - **Failed:** `0`.
  - **Skipped:** `0`.
  - **Warning:** `1` (`DeprecationWarning` từ `langchain_community.vectorstores.FAISS`).
- **Các nhóm chức năng đã được kiểm thử:**
  - Unit & Integration Stage 1–6.9 (`test_stage1_*` đến `test_stage6_5_1_*`, `test_stage5_handoff.py`, `test_stage6_evaluation_and_e2e.py`).
  - Enterprise: Versioned FAISS & E5 prefix (`test_rag_versioned_index.py`), LLM Router & Circuit Breaker (`test_llm_router.py`), Tool Idempotency (`test_tool_idempotency_timeout.py`), Order Outbox (`test_order_outbox.py`), Messenger Queue/Concurrency (`test_messenger_queue_concurrency.py`), Security & Team Isolation (`test_security_and_isolation.py`), Backup/Restore (`test_backup_restore.py`), Semantic Cache (`test_semantic_cache.py`), Stress 10/50/100 senders (`test_concurrent_senders.py`).
  - Escalation & Integrations: `test_escalation.py`, `test_chat_api.py`, `test_knowledge_api.py`, `test_rag_and_integrations.py`, `test_validators.py`.
- **Phân biệt phạm vi kiểm thử:** Toàn bộ 136 test trên chạy bằng dữ liệu giả lập, SQLite tạm, `FakeDeterministicEmbeddings`, fake/scripted LLM, HTTP mock và `FakeGSpreadClient`. Chưa thể coi kết quả test tự động là bằng chứng hệ thống đã sẵn sàng production 100% khi chưa xác thực trên các dịch vụ live thật.

---

## X. Những vấn đề còn tồn tại

1. **Ba xung đột tri thức nghiệp vụ giữ trạng thái `pending_verification` (không tự ý quyết định):**
   - **Pháp nhân DT Food:** `Công ty Cổ phần DT FOOD` hay `Công ty TNHH DT Food`.
   - **Barcode sản phẩm `DT-YT800`:** `8936150492261` hay `8938548844386`.
   - **Khuyến mãi `DT-YS70`:** Không nhất quán giữa mục II và ghi chú mục III trong tài liệu nguồn.
2. **Các tích hợp live chưa xác minh trong môi trường thực tế:**
   - **Groq API live:** Chưa thực hiện request thật tới `GROQ_API_KEY` trong đợt kiểm tra này.
   - **Facebook Messenger live:** Chưa kiểm tra kết nối từ Meta Webhook thật (`MESSENGER_APP_SECRET`, `MESSENGER_PAGE_ACCESS_TOKEN`).
   - **Google Sheets live:** Chưa kiểm tra ghi thật lên Google Spreadsheet bằng `credentials.json` / `GOOGLE_CREDENTIALS_JSON`.
3. **Vấn đề kỹ thuật / thư viện còn tồn tại:**
   - `DeprecationWarning` từ `langchain-community` (`FAISS`).
   - `pyproject.toml` và `uv.lock` cần bổ sung lại các gói FAISS/HuggingFace (`faiss-cpu`, `langchain-community`, `langchain-huggingface`, `sentence-transformers`) nếu build Docker image mới dùng local HuggingFace embeddings + FAISS.
   - `SQLite` phù hợp single-instance; nếu scale nhiều worker/container độc lập cần nâng cấp sang PostgreSQL + Redis/RabbitMQ theo thiết kế Provider đã tách sẵn.

---

## XI. Triển khai và vận hành

- **Cài đặt môi trường local:**
  - Yêu cầu Python `>=3.12` và `uv`. Cài đặt dependencies trong `.venv` bằng `uv sync`.
- **Các biến môi trường cần thiết (chỉ liệt kê tên biến, không ghi giá trị bí mật):**
  - Chung & Bảo mật: `APP_ENV`, `DEFAULT_TEAM_ID`, `APP_API_KEYS`, `REQUIRE_AUTH_FOR_CHAT`, `CORS_ORIGINS`, `DB_PATH`, `FAISS_DIR`, `STORAGE_DIR`.
  - LLM: `LLM_PROVIDER`, `GROQ_API_KEY`, `GROQ_MODEL`, `LLM_API_KEY`, `LLM_BASE_URL`, `LLM_FALLBACK_ENABLED`.
  - Embedding & RAG: `EMBEDDING_PROVIDER`, `EMBEDDING_MODEL`, `GEMINI_API_KEY`, `HF_TOKEN`, `EMBEDDING_API_KEY`, `EMBEDDING_BASE_URL`, `WARMUP_ON_STARTUP`, `SEED_ON_STARTUP`.
  - Messenger: `ENABLE_MESSENGER`, `MESSENGER_VERIFY_TOKEN`, `MESSENGER_APP_SECRET`, `MESSENGER_PAGE_ACCESS_TOKEN`.
  - Google Sheets & Orders: `ENABLE_GOOGLE_SHEET`, `GOOGLE_SHEET_ID`, `GOOGLE_CREDENTIALS_PATH`, `GOOGLE_CREDENTIALS_JSON`, `GOOGLE_SHEET_NAME`, `GOOGLE_SUPPORT_SHEET_NAME`, `ORDER_SINK_PROVIDER`, `ORDER_WEBHOOK_URL`, `ORDER_WEBHOOK_SECRET`.
- **Chạy ứng dụng local:** `uv run uvicorn app.main:app --reload --port 8000`
- **Chạy kiểm thử:** `.\.venv\Scripts\pytest.exe -q`
- **Chạy Docker:** `docker compose up --build -d` (gồm service `api` mount volume `chatbot_storage:/app/storage` và `cloudflared` tunnel).
- **Triển khai Render:** Đã có `render.yaml` (`runtime: docker`, `healthCheckPath: /health`, mặc định `EMBEDDING_PROVIDER=gemini` để giảm RAM trên gói free). Lưu ý cấu hình persistent disk nếu muốn giữ SQLite/FAISS qua các lần restart trên Render.
- **Health check, Logging & Bảo mật:** Kiểm tra sống qua `GET /health` và sẵn sàng qua `GET /health/ready`; log qua `app/core/logging.py` đã lọc key/token; luôn bật `MESSENGER_APP_SECRET` và `APP_API_KEYS` mạnh khi chạy production, không commit `.env` hay `credentials.json`.

---

## XII. Đánh giá tổng kết và hướng phát triển

- **Kết quả đạt được:** Hệ thống đã chuyển từ một chatbot RAG đơn giản sang nền tảng tư vấn có kiểm soát (Stage 1–6.9), chống bịa giá/khuyến mãi, quản lý ngữ cảnh đa lượt, chuyển tiếp nhân viên có cấu trúc (`HO-...` + `support_escalations`), hàng đợi Messenger bền vững, transactional order outbox, versioned FAISS + rollback, và đạt `136 passed, 1 warning` sau hợp nhất `upstream/main`.
- **Các công việc bắt buộc trước khi đưa vào vận hành thực tế:**
  1. Xác minh và chốt 3 knowledge conflicts đang `pending_verification` với doanh nghiệp DT Food.
  2. Đồng bộ lại `faiss-cpu`, `langchain-community`, `langchain-huggingface`, `sentence-transformers` vào `pyproject.toml`/`uv.lock` nếu triển khai Docker với FAISS local.
  3. Chạy smoke test có kiểm soát với `GROQ_API_KEY`, Messenger Webhook/Page thử nghiệm và Google Spreadsheet thử nghiệm thật.
  4. Thiết lập lịch backup tự động định kỳ qua `BackupService` (SQLite + FAISS cùng manifest nhất quán).
- **Hướng phát triển tiếp theo:**
  - Bổ sung giao diện/API quản trị cho nhân viên cập nhật trạng thái `handoff_requests` (`accepted`/`closed`) và xử lý dead-letter `order_outbox`.
  - Đưa `EscalationService` ghi Google Sheets vào cơ chế retry nền bất đồng bộ tương tự `order_outbox`.
  - Khi lưu lượng vượt ngưỡng single-instance SQLite, chuyển sang PostgreSQL và hàng đợi phân tán (Redis/RabbitMQ) dựa trên các lớp Provider đã trừu tượng hóa.
