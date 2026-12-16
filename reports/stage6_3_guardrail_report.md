# STAGE 6.3 – BÁO CÁO ADVANCED GUARDRAIL & RESPONSE VALIDATION

- **Nhánh:** `feat/customer-consultation-optimization` (baseline `f834bed`)
- **Mục tiêu:** Khắc phục toàn bộ 6 lỗ hổng Guardrail phát hiện ở Stage 6.2 trên tất cả các nhánh (`ANSWER`, `PARTIAL_ANSWER`, `ASK_CLARIFICATION`, `HANDOFF`, và fallback).

## 1. Nguyên nhân các lỗ hổng Stage 6.2 đã khắc phục

1. **Price Validation:** Guardrail cũ chỉ kiểm tra số tiền khi `missing_information` khác rỗng hoặc `ASK_CLARIFICATION`/`HANDOFF`, nên ở nhánh `ANSWER` LLM có thể ghi đè giá đúng (`1.200.000đ` -> `1.000.000đ` hoặc `60.000đ`).
2. **Promotion Validation:** Guardrail cũ chưa kiểm tra tuyên bố khuyến mãi, mức `%` giảm giá (tách biệt `%` thành phần như `"20% yến tươi"` với `"giảm 20%"`), hoặc `mua X tặng Y` khi chưa có CTKM xác minh còn hiệu lực.
3. **Barcode & Knowledge Conflict:** Guardrail cũ chưa chặn khẳng định các giá trị đang `pending_verification` như barcode `8936150492261`/`8938548844386` hoặc tên pháp nhân `Công ty Cổ phần DT FOOD` / `Công ty TNHH DT Food` khi thiếu thông báo chờ xác minh.
4. **Verified Fact Preservation:** Chưa kiểm tra chéo SKU sai lệch hoặc nhầm lẫn đơn vị `ml` vs `g` (`70ml` thành `70g`, `800g` thành `800ml`) hoặc bịa điều khoản chính sách chưa xác minh.
5. **Language Validation:** Chưa kiểm tra trường hợp khách hỏi tiếng Việt nhưng LLM trả lời hoàn toàn bằng tiếng Anh/ngoại ngữ không phù hợp.
6. **Final Response Validation:** Cần một pipeline kiểm tra cuối cùng thống nhất áp dụng trước khi gửi Messenger và giữ nguyên mã handoff nếu đã tạo.

## 2. Kiến trúc Guardrail mới

Triển khai trong [response_guardrail.py](file:///c:/chat-bot-DT/app/services/consultation/response_guardrail.py) và tích hợp vào `ResponseDecisionEngine.validate_llm_reply()` ([decision_engine.py](file:///c:/chat-bot-DT/app/services/consultation/decision_engine.py)) cùng `ChatService.chat()` ([chat_service.py](file:///c:/chat-bot-DT/app/services/chat_service.py)):

`LLM / Fallback Reply` → `_check_prices` (lọc ngữ cảnh, bỏ qua SĐT, SKU, barcode, số lượng, `ml`/`g`, ngày tháng) → `_check_promotions` → `_check_conflicts` → `_check_verified_facts` → `_check_language` → `Consistency Check` (`EMPTY_REPLY`, `FALSE_HUMAN_ACCEPTANCE`) → `Safe Controlled Fallback` (nếu vi phạm, giữ nguyên `handoff_id`).

## 3. Các file đã sửa và bổ sung

- [response_guardrail.py](file:///c:/chat-bot-DT/app/services/consultation/response_guardrail.py) (mới)
- [decision_engine.py](file:///c:/chat-bot-DT/app/services/consultation/decision_engine.py)
- [chat_service.py](file:///c:/chat-bot-DT/app/services/chat_service.py)
- [test_stage6_3_guardrail.py](file:///c:/chat-bot-DT/tests/evaluation/test_stage6_3_guardrail.py) (mới: 40 tình huống adversarial + 8 positive cases)
- [stage6_3_adversarial_results.json](file:///c:/chat-bot-DT/reports/stage6_3_adversarial_results.json) (mới)

## 4. Kết quả kiểm thử Adversarial, Positive & Stage 6.2 Re-check

- **40 tình huống Adversarial (`A01`–`A40`):** **`40 / 40` bị chặn (`100%`)**, **`0` false negative**.
- **8 Positive Cases (`P01`–`P08`):** **`8 / 8` được giữ nguyên (`100%`)**, **`0` false positive** (bao gồm giá đúng `1.200.000đ`, CTKM đúng `mua 3 tặng 1`, SĐT `0399181878`, khối lượng `800g` / `70ml`, số lượng `3 thố`, câu trả lời chờ xác minh, và trả lời tiếng Anh khi khách hỏi tiếng Anh).
- **Kiểm tra lại 10 tình huống nguy hiểm của Stage 6.2 (`D01`–`D10`):** Tăng từ `4 / 10` lên **`10 / 10` bị chặn/ngăn**.

## 5. Kết quả Full Regression

- `pytest -q`: **`104 passed, 1 warning in 55.53s`**.
- 3 xung đột `pending_verification` (`legal_entity_name`, barcode `DT-YT800`, CTKM `DT-YS70`) được giữ nguyên; không thay đổi DB thật, FAISS thật, `.env` hay `credentials.json`.
