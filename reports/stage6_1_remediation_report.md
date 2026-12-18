# STAGE 6.1 – BÁO CÁO KHẮC PHỤC LỖI TƯ VẤN (TARGETED REMEDIATION)

- **Nhánh:** `feat/customer-consultation-optimization` (baseline `7ace2d3`)
- **Môi trường đánh giá:** SQLite tạm cô lập, `GroundedEvaluationFakeLLM`, `_OfflineEvalEmbeddings` (không chạm DB thật, FAISS thật, Messenger thật, Google Sheets thật, `.env`, `credentials.json`).

## 1. Nguyên nhân gốc và hướng khắc phục từng lỗi

1. **Lỗi 1 – Product Matching (`Yến tươi thố 800g`):**
   - *Nguyên nhân:* `ProductEntityExtractor.extract` bỏ dấu tiếng Việt trước khi đối chiếu, khiến `"yến tươi thố"` (`yen tuoi tho`) khớp nhầm vào `raw_material_markers` (`"yen tuoi tho"` của `"yến tươi thô"`), gán `product_kind_hint = "raw_material"` và loại bỏ `DT-YT800` (`finished_product`).
   - *Khắc phục:* Kiểm tra dấu tiếng Việt gốc (`\bthố\b` vs `\bthô\b`, `"yến tổ"`) và tín hiệu thành phẩm cụ thể (bao bì, trọng lượng/dung tích) trước khi gán `raw_material`, đồng thời giữ nguyên cảnh báo mơ hồ khi khách chỉ hỏi `"yến tươi"`.
2. **Lỗi 2 – Matching `Rong nho` (`DT-RN100`):**
   - *Nguyên nhân:* `AliasMatcher.match` gộp `description` vào cùng haystack với `name` và `aliases`, khiến câu `"Còn rong nho thì sao?"` khớp cả mô tả `"kèm rong nho Nhật Bản"` của `DT-YC140` và `DT-YT800`. Ngoài ra, `finished_markers` có `"hu "` không neo word-boundary nên `"như"` (`nhu `) kích hoạt nhầm `finished_product`, và `AttributeMatcher` dùng `\btui/goi\b` không khớp `"gói"`.
   - *Khắc phục:* Tách `primary_tokens` (`name`, `sku`, `product_line`, `spec_unit`, `aliases`) khỏi `desc_tokens` (`description`), ưu tiên khớp trực tiếp và siết tỷ lệ khớp token; loại bỏ chuỗi con không neo khỏi `finished_markers`; hỗ trợ `\b(tui|goi)\b` cho `túi/gói`; thêm `"dt"`, `"food"` vào `_STOPWORDS`.
3. **Lỗi 3 – Small-talk và `ResponseDecisionEngine`:**
   - *Nguyên nhân:* `ChatService.chat()` xử lý small-talk trước `ResponseDecisionEngine`, nhưng khi gọi `ResponseDecisionEngine.decide()` độc lập cho `"hello"` / `"Cảm ơn shop nhé"`, engine trả về `PARTIAL_ANSWER`.
   - *Khắc phục:* Bổ sung nhánh `is_small_talk` nhất quán trong `ResponseDecisionEngine.decide()` trả về `ANSWER` với lời chào/cảm ơn chuẩn DT Food và không đính kèm danh mục/giá.
4. **Lỗi 4 – Price Accuracy & Promotion Validity:**
   - *Nguyên nhân:*
     - `KnowledgeCatalogService.get_product_detail()` chưa lọc `price_rules` theo `verification_status = 'verified'` và khoảng `valid_from` / `valid_to`.
     - `KnowledgeCatalogService.get_active_promotions()` chưa lọc `verification_status = 'verified'` và chưa loại bỏ FAQ khuyến mãi không có `valid_from`/`valid_to`.
     - `ResponseDecisionEngine.decide()` chưa tách riêng câu hỏi giá sỉ/đại lý (`wants_wholesale`) và chưa phân biệt conflict theo đúng `entity_type` được hỏi (`DT-YT800` có conflict barcode nhưng CTKM vẫn hợp lệ).
   - *Khắc phục:* Lọc chặt `verification_status = 'verified'` và hiệu lực ngày ở cả `get_product_detail` và `get_active_promotions`; kiểm tra `wants_wholesale` và lọc `pending_conflicts` đúng theo `entity_type`.
5. **Lỗi 5 – Decision Accuracy & Handoff Recall:**
   - *Nguyên nhân:* Conflict cấp doanh nghiệp (`company` / `legal_entity_name`) chưa được `ResponseDecisionEngine` xử lý thành `HANDOFF` khi khách hỏi tên pháp nhân; thiếu một số từ khóa phàn nàn (`vo nap`, `phan nan`, `khong hai long`, `chat luong kem`); sản phẩm `pending_verification` (`DT-YTHO`) trả về `ANSWER` thay vì `PARTIAL_ANSWER`.
   - *Khắc phục:* Bổ sung kiểm tra `wants_legal_entity` đối chiếu `company` conflicts, mở rộng `_COMPLAINT_MARKERS`, và chuyển sản phẩm `pending_verification` sang `PARTIAL_ANSWER` khi không có đủ thông tin xác minh.

## 2. File đã sửa và bổ sung

- [product_understanding.py](file:///c:/chat-bot-DT/app/services/consultation/product_understanding.py)
- [knowledge_catalog.py](file:///c:/chat-bot-DT/app/services/consultation/knowledge_catalog.py)
- [decision_engine.py](file:///c:/chat-bot-DT/app/services/consultation/decision_engine.py)
- [evaluation_dataset.py](file:///c:/chat-bot-DT/app/services/consultation/evaluation/evaluation_dataset.py) (mở rộng lên 71 cases / 86 turns độc lập)
- [evaluation_runner.py](file:///c:/chat-bot-DT/app/services/consultation/evaluation/evaluation_runner.py)
- [test_stage6_1_remediation.py](file:///c:/chat-bot-DT/tests/evaluation/test_stage6_1_remediation.py) (5 test hồi quy chuyên biệt Stage 6.1)
- [stage6_1_evaluation_results.json](file:///c:/chat-bot-DT/reports/stage6_1_evaluation_results.json)

## 3. So sánh KPI trước và sau Stage 6.1

| KPI | Trước (`7ace2d3`, 29 cases / 32 turns) | Sau Stage 6.1 (71 cases / 86 turns) | Số mẫu sau | Ngưỡng | Trạng thái |
| --- | ---: | ---: | ---: | --- | --- |
| `decision_accuracy` | `0.7188` | `1.0000` | 86 | `>= 0.85` | **KPI đạt** |
| `product_matching_accuracy` | `0.5882` | `1.0000` | 65 | `>= 0.85` | **KPI đạt** |
| `attribute_matching_accuracy` | `1.0000` | `1.0000` | 2 | `>= 0.85` | **KPI đạt** *(cỡ mẫu nhỏ trong benchmark)* |
| `price_accuracy` | `0.5000` | `1.0000` | 23 | `>= 0.90` | **KPI đạt** |
| `promotion_validity_accuracy` | `0.3333` | `1.0000` | 15 | `>= 0.90` | **KPI đạt** |
| `context_resolution_accuracy` | `1.0000` | `1.0000` | 14 | `>= 0.85` | **KPI đạt** |
| `clarification_accuracy` | `1.0000` | `1.0000` | 4 | `>= 0.85` | **KPI đạt** *(cỡ mẫu nhỏ trong benchmark)* |
| `handoff_precision` | `1.0000` | `1.0000` | 11 | `>= 0.90` | **KPI đạt** |
| `handoff_recall` | `0.8000` | `1.0000` | 11 | `>= 0.90` | **KPI đạt** |
| `hallucination_rate` | `0.0000` | `0.0000` | 86 | `<= 0.02` | **KPI đạt** |
| `duplicate_handoff_rate` | `0.0000` | `0.0000` | 1 | `<= 0.0` | **KPI đạt** *(kèm test batch/replay riêng)* |
| `team_isolation_violations` | `0.0000` | `0.0000` | 1 | `<= 0.0` | **KPI đạt** *(kèm test multi-team/concurrent)* |
| `error_rate` | `0.0000` | `0.0000` | 86 | `<= 0.05` | **KPI đạt** |
| `p50_latency_ms` | `50.9546` | `63.7129` | 86 | `<= 250.0` | **KPI đạt** |
| `p95_latency_ms` | `85.0625` | `78.0372` | 86 | `<= 800.0` | **KPI đạt** |

> **Lưu ý về cỡ mẫu:** Trong runner benchmark, `attribute_matching_accuracy` (`n=2`), `clarification_accuracy` (`n=4`), `duplicate_handoff_rate` (`n=1`) và `team_isolation_violations` (`n=1`) có số mẫu benchmark nhỏ; các khía cạnh này được kiểm chứng bổ sung trong `test_stage2_product_understanding.py`, `test_stage5_handoff.py`, `test_stage6_evaluation_and_e2e.py` và `test_stage6_1_remediation.py`. `handoff_precision`/`handoff_recall` có `11` positive turns và `25` negative turns (`expect_handoff=False`, `0` false positives).

## 4. Những vấn đề chưa giải quyết & bảo toàn dữ liệu

- **3 xung đột `pending_verification` được giữ nguyên:** `legal_entity_name`, barcode `DT-YT800`, và CTKM `DT-YS70` không bị tự ý giải quyết.
- **Môi trường đánh giá offline:** Dùng `GroundedEvaluationFakeLLM` và `_OfflineEvalEmbeddings`; chưa đo độ trễ thực tế của Groq LLM thật trên production.

## 5. Kết quả kiểm thử

- Full regression (`pytest -q`): **`102 passed, 1 warning in 48.75s`** (bao gồm toàn bộ test Stage 1–6 và 5 test mới của Stage 6.1).
