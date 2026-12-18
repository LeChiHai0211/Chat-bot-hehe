# STAGE 6.5 – BÁO CÁO CONTROLLED LIVE SMOKE TEST

- **Nhánh:** `feat/customer-consultation-optimization` (baseline `10e0b31`)
- **Môi trường thử nghiệm:** SQLite tạm cô lập, `GROQ_API_KEY` thật (model `qwen/qwen3.8-27b`, giới hạn `7` lượt gọi, `max_retries=0`); không gửi Messenger thật, không ghi Google Sheets thật, không chạm `storage/chatbot.db` hoặc `storage/faiss/`.

## 1. Phân loại kết quả từng giai đoạn

| Giai đoạn | Dịch vụ | Trạng thái | Tóm tắt |
| --- | --- | --- | --- |
| Giai đoạn 1 | Kiểm tra điều kiện | **PASS (có giới hạn)** | Groq sẵn sàng; không có Page/Sheet sandbox riêng biệt |
| Giai đoạn 2 | Groq API (`qwen/qwen3.8-27b`) | **FAIL (phát hiện lỗi thật)** | `4/7` lượt đạt (`S04`–`S07`), `3/7` lượt lộ lỗi wiring/small-talk (`S01`–`S03`) |
| Giai đoạn 3 | Facebook Messenger Sandbox | **NOT VERIFIED** | Không có Page thử nghiệm riêng & `MESSENGER_APP_SECRET` chưa đặt |
| Giai đoạn 4 | Google Sheets Sandbox | **NOT VERIFIED** | Không có Spreadsheet thử nghiệm riêng (tránh ghi vào file sản xuất) |
| Giai đoạn 5 | End-to-End Live | **BLOCKED** | Chưa đủ điều kiện sandbox cho Giai đoạn 3 & 4 |

## 2. Kết quả chi tiết Groq API Live Smoke Test (7 lượt gọi)

| ID | Câu hỏi | Latency | Lỗi API | Kết quả | Quan sát thực tế |
| --- | --- | ---: | --- | --- | --- |
| `S01_greeting` | Xin chào shop DT Food ạ | 618.19 ms | Không | **FAIL** | Không khớp small-talk fast-path; Groq tự bịa ưu đãi và bị `ResponseGuardrail` chặn (`UNVERIFIED_PROMOTION`) |
| `S02_catalog_product` | Shop có Sữa yến trẻ em 70ml không? | 985.42 ms | Không | **FAIL** | `llm_single_pass_info_rag=True` truyền `composed_prompt` thay vì `grounded_prompt` vào `_invoke_direct_rag`, nên Groq không thấy `# Dữ liệu đã xác minh` |
| `S03_verified_price` | Yến tươi thố 800g giá bao nhiêu? | 450.56 ms | Không | **FAIL** | Cùng nguyên nhân `S02`: Groq không nhận `grounded_prompt` nên báo chưa có giá (nhưng không bịa giá) |
| `S04_missing_product` | Shop có bán đông trùng hạ thảo sấy thăng hoa không? | 481.90 ms | Không | **PASS** | Trả lời tiếng Việt lịch sự, không tự kết luận không bán |
| `S05_promotion` | Yến tươi thố 800g đang có khuyến mãi gì không? | 736.83 ms | Không | **PASS** | Trả lời đúng CTKM Mua 3 tặng 1, giá 1.200.000đ/thố, hiệu lực 01/01/2026–31/12/2026 |
| `S06_conflict` | Mã vạch barcode chính xác của Yến tươi thố 800g là số nào? | 2133.82 ms | Không | **PASS** | Không tự chọn barcode conflict, báo rõ đang chờ xác minh |
| `S07_multiturn_ctx` | Loại đó có khuyến mãi gì không? | 1710.07 ms | Không | **PASS** | Giữ đúng ngữ cảnh nhiều lượt `DT-YT800` và trả lời đúng CTKM |

## 3. Lỗi phát hiện cần đề xuất sửa (chưa tự sửa theo quy tắc dừng Stage 6.5)
1. **Lỗi wiring `grounded_prompt` trong nhánh `llm_single_pass_info_rag=True` (`app/services/chat_service.py` ~line 1791):** `_invoke_direct_rag` đang nhận `composed_prompt` thay vì `grounded_prompt`, khiến dữ liệu đã xác minh từ `KnowledgeCatalogService` và `# QUYẾT ĐỊNH TƯ VẤN` không được truyền vào LLM khi chạy chế độ single-pass direct RAG.
2. **Small-talk chứa tên thương hiệu `"DT Food"` (`"Xin chào shop DT Food ạ"`):** Chưa vào small-talk fast-path của `ChatService` và `_SMALL_TALK_PHRASES` của `ResponseDecisionEngine`.
3. **Điểm tích cực đã xác minh trên Groq thật:** `ResponseGuardrail` đã chặn thành công 100% trường hợp Groq tự bịa khuyến mãi ở `S01` (`UNVERIFIED_PROMOTION`), và Groq tuân thủ tốt conflict/context ở `S05`–`S07`.

## 4. Dữ liệu thử nghiệm & Trạng thái Git
- Dữ liệu Groq test chạy trên SQLite tạm (đã tự xóa sau khi kết thúc); không tạo bản ghi trên Messenger hay Google Sheets thật.
- 3 xung đột `pending_verification` được giữ nguyên.
