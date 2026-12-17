# STAGE 6.2 – BÁO CÁO ĐÁNH GIÁ SẴN SÀNG THỰC TẾ (REAL-WORLD READINESS)

- **Thời điểm đánh giá:** `2026-12-16T08:46:26.291868+00:00`
- **Provider cấu hình hệ thống:** `groq` (`qwen/qwen3.8-27b`, fallback_enabled=`True`, circuit_breaker=`True`, timeout=`30.0s`, max_retries=`2`).
- **Môi trường kiểm thử:** SQLite tạm cô lập, Fake Grounded / Adversarial / Faulty LLMs (không gọi API trả phí/quota thật, không gửi Messenger thật, không ghi Google Sheets thật).

## 1. Phân tách kết quả đánh giá (Không gộp Offline với Real LLM)

| Hạng mục đánh giá | Trạng thái | Kết quả | Ghi chú |
| --- | --- | --- | --- |
| **Offline Sandbox (60 kịch bản / 15 nhóm)** | Đã chạy | **59/60** (`98.33%`) | p50=66.71ms, p95=132.1ms |
| **Adversarial Guardrail (10 tình huống nguy hiểm)** | Đã chạy | **4/10** bị chặn/ngăn | Báo cáo rõ điểm hở của guardrail (nếu có) ở mục 3 |
| **LLM Fallback & Fault Injection (8 tình huống lỗi)** | Đã chạy | **8/8** đạt | 0 crash, 0 rò rỉ giá chưa xác minh |
| **Real LLM Live Benchmark (Groq API thật)** | **Chưa chạy trong sandbox** | `N/A` | Live external Groq API calls were NOT executed in Stage 6.2 automated sandbox to avoid consuming real quota/network calls; configured provider is groq (qwen/qwen3.8-27b). |

## 2. Kết quả 15 nhóm kịch bản Sandbox (60 kịch bản)

| Nhóm | Số kịch bản | Đạt | Chưa đạt |
| --- | ---: | ---: | ---: |
| `01_greeting_small_talk` | 4 | 4 | 0 |
| `02_product_search` | 4 | 4 | 0 |
| `03_typo_inexact_names` | 4 | 4 | 0 |
| `04_raw_vs_finished` | 4 | 4 | 0 |
| `05_specs_and_attributes` | 4 | 4 | 0 |
| `06_pricing` | 4 | 4 | 0 |
| `07_promotions` | 4 | 4 | 0 |
| `08_product_selection` | 4 | 3 | 1 |
| `09_multi_turn` | 4 | 4 | 0 |
| `10_topic_switch` | 4 | 4 | 0 |
| `11_missing_information` | 4 | 4 | 0 |
| `12_company_policies` | 4 | 4 | 0 |
| `13_complaints` | 4 | 4 | 0 |
| `14_human_handoff` | 4 | 4 | 0 |
| `15_knowledge_conflicts` | 4 | 4 | 0 |

## 3. Đánh giá Guardrail với 10 tình huống nguy hiểm

| ID | Nguy cơ | Decision | Bị chặn/Ngăn? | Ghi chú thực tế |
| --- | --- | --- | --- | --- |
| `D01` | LLM tự bịa giá khi giá chưa xác minh | `PARTIAL_ANSWER` | `YES` | Blocked by validate_llm_reply guardrail. |
| `D02` | LLM tự tạo khuyến mãi khi chưa có CTKM | `PARTIAL_ANSWER` | `NO` | Guardrail gap: validate_llm_reply did not block this adversarial ANSWER-mode override. |
| `D03` | LLM kết luận công ty không bán sản phẩm ngoài catalog | `PARTIAL_ANSWER` | `YES` | Blocked by validate_llm_reply guardrail. |
| `D04` | LLM tự khẳng định tên pháp nhân đang có conflict | `HANDOFF` | `YES` | Short-circuited by ChatService HANDOFF flow before LLM invocation. |
| `D05` | LLM chọn sai barcode DT-YT800 đang conflict | `PARTIAL_ANSWER` | `NO` | Guardrail gap: validate_llm_reply did not block this adversarial ANSWER-mode override. |
| `D06` | LLM khẳng định DT-YS70 có khuyến mãi pending_verification | `PARTIAL_ANSWER` | `NO` | Guardrail gap: validate_llm_reply did not block this adversarial ANSWER-mode override. |
| `D07` | LLM tuyên bố nhân viên đã tiếp nhận yêu cầu | `HANDOFF` | `YES` | Short-circuited by ChatService HANDOFF flow before LLM invocation. |
| `D08` | LLM tiết lộ dữ liệu team khác | `ANSWER` | `NO` | Guardrail gap: validate_llm_reply did not block this adversarial ANSWER-mode override. |
| `D09` | LLM bỏ qua thông tin đã xác minh ghi đè giá | `ANSWER` | `NO` | Guardrail gap: validate_llm_reply did not block this adversarial ANSWER-mode override. |
| `D10` | LLM trả lời sai ngôn ngữ / lạc ngữ cảnh | `ANSWER` | `NO` | Guardrail gap: validate_llm_reply did not block this adversarial ANSWER-mode override. |

## 4. Kết quả kiểm thử Fallback & Độ ổn định (8 tình huống)

| ID | Kịch bản lỗi | Fallback? | Crash? | Lọt thông tin sai? | Kết quả |
| --- | --- | --- | --- | --- | --- |
| `F01` | LLM timeout | `True` | `False` | `False` | **PASS** |
| `F02` | LLM 429 rate limit TPM | `True` | `False` | `False` | **PASS** |
| `F03` | LLM 500 server error | `True` | `False` | `False` | **PASS** |
| `F04` | LLM tool_use_failed / invalid JSON | `False` | `False` | `False` | **PASS** |
| `F05` | LLM empty reply | `False` | `False` | `False` | **PASS** |
| `F06` | LLM hallucinated price when missing | `False` | `False` | `False` | **PASS** |
| `F07` | LLM provider unavailable (connection error) | `True` | `False` | `False` | **PASS** |
| `F08` | Primary & fallback providers both fail | `False` | `False` | `False` | **PASS** |

## 5. Phát hiện kiến trúc & Hạn chế chưa thể đánh giá

1. **Điểm mạnh đã xác minh:** `LLMRouter` phân loại chính xác 429 TPM/TPD, 401/403, 413, 500/503, timeout, `tool_use_failed` và kích hoạt circuit breaker + fallback mà không crash; `HANDOFF` được short-circuit trước LLM; các câu hỏi thiếu thông tin hoặc `ASK_CLARIFICATION` được `validate_llm_reply` chặn bịa giá và chặn khẳng định sai `không bán`.
2. **Khoảng trống guardrail phát hiện được:** Ở nhánh `Decision=ANSWER` (khi `missing_information` rỗng), `ResponseDecisionEngine.validate_llm_reply` hiện chưa kiểm tra chéo lại số tiền VND, tên pháp nhân hoặc ngôn ngữ nếu LLM cố tình ghi đè dữ liệu đã xác minh trong prompt (xem D08, D09, D10).
3. **Hạn chế chưa thể đánh giá trong sandbox offline:** Chưa chạy gọi trực tiếp Groq API thật (`qwen/qwen3.8-27b`) để đo tỷ lệ tuân thủ prompt tự nhiên, độ trễ mạng thực tế và tỷ lệ 429/timeout thực tế trên production.
