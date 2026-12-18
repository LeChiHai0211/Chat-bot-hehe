# STAGE 6.5.1 – BÁO CÁO KHẮC PHỤC LỖI LIVE SMOKE TEST

- **Nhánh:** `feat/customer-consultation-optimization` (baseline `2f7c21e`)

## 1. Nguyên nhân gốc
1. **Lỗi 1 – Direct RAG bỏ qua `grounded_prompt`:** Trong [chat_service.py](file:///c:/chat-bot-DT/app/services/chat_service.py), các đường gọi `_invoke_direct_rag` (single-pass info RAG, `tool_use_failed` fallback, `429`/`413` compact fallback, và retry greeting) truyền `composed_prompt` thay vì `grounded_prompt` / `consultation_suffix`. Khi FAISS rỗng, LLM không nhận được `# NGỮ CẢNH SẢN PHẨM ĐÃ XÁC ĐỊNH` và `# QUYẾT ĐỊNH TƯ VẤN`.
2. **Lỗi 2 – Small-talk chứa tên thương hiệu `DT Food`:** `_SMALL_TALK_ALLOWED_TOKENS` trong `ChatService` chưa có `"dt"`, `"food"`, `"dtfood"`, `"sieu"`, `"thi"`, và `_classify_small_talk` chưa xử lý lời gọi thuần `"DT Food ơi."`, khiến `"Xin chào shop DT Food ạ"` rơi vào luồng RAG/DecisionEngine.

## 2. File đã sửa và test mới
- [chat_service.py](file:///c:/chat-bot-DT/app/services/chat_service.py): thêm `prompt_already_grounded: bool = False` vào `_invoke_direct_rag`, truyền `grounded_prompt` ở đường single-pass, `tool_use_failed` fallback và corrective retry, đồng thời giữ `consultation_suffix` ở compact `429`/`413` fallback; mở rộng `_SMALL_TALK_ALLOWED_TOKENS` + pure vocative `"oi"` check.
- [decision_engine.py](file:///c:/chat-bot-DT/app/services/consultation/decision_engine.py): bổ sung các cụm chào/cảm ơn có `"dt food"` vào `_SMALL_TALK_PHRASES`.
- [test_stage6_5_1_remediation.py](file:///c:/chat-bot-DT/tests/evaluation/test_stage6_5_1_remediation.py): 3 test hồi quy mới chứng minh nội dung `grounded_prompt` thực sự được truyền tới LLM (kể cả khi FAISS rỗng hoặc fallback) và small-talk thương hiệu không phân loại nhầm câu hỏi nghiệp vụ.

## 3. Kết quả Full Regression
- `pytest -q`: **`107 passed, 1 warning in 58.20s`**.

## 4. Kết quả chạy lại `S01`–`S03` trên Groq API thật (`qwen/qwen3.8-27b`, `max_retries=0`)
| ID | Câu hỏi | Prompt Path | Latency | Guardrail | Kết quả |
| --- | --- | --- | ---: | --- | --- |
| `S01_greeting` | Xin chào shop DT Food ạ. | `small_talk_greeting_path` | 1518.68 ms | PASS | **PASS** — chào tự nhiên, không bịa giá/CTKM |
| `S02_catalog_product` | Shop có Sữa yến trẻ em 70ml không? | `single_pass_grounded_prompt` | 466.58 ms | PASS | **PASS** — tìm đúng `DT-YS70` & giá `60.000đ/hũ` khi FAISS rỗng |
| `S03_verified_price` | Yến tươi thố 800g giá bao nhiêu? | `single_pass_grounded_prompt` | 506.22 ms | PASS | **PASS** — báo đúng `1.200.000đ` & CTKM `mua 3 tặng 1` |

## 5. Vấn đề còn tồn tại & Bảo toàn dữ liệu
- Facebook Messenger Sandbox & Google Sheets Sandbox vẫn ở trạng thái `NOT VERIFIED` như Stage 6.5 (do chưa có Page/Sheet thử nghiệm tách biệt).
- 3 xung đột `pending_verification` (`legal_entity_name`, barcode `DT-YT800`, CTKM `DT-YS70`) được giữ nguyên; `.env`, `credentials.json`, `storage/chatbot.db`, `storage/faiss/` không bị thay đổi.
