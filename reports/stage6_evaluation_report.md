# STAGE 6 – BÁO CÁO ĐÁNH GIÁ VÀ TÍCH HỢP HỆ THỐNG TƯ VẤN DT FOOD

- **Thời điểm chạy:** `2026-12-16T08:26:53.566694+00:00`
- **Môi trường đánh giá:** SQLite tạm cô lập, Fake Grounded LLM & Offline Embeddings (không chạm DB thật, FAISS thật, Messenger thật, Google Sheets thật).
- **Tổng số kịch bản (cases):** 29 | **Đạt:** 17 | **Chưa đạt:** 12
- **Tổng số lượt hội thoại (turns):** 32

## 1. Bảng kết quả KPI

| KPI | Giá trị thực đo | Số mẫu | Ngưỡng mục tiêu | Đơn vị | Trạng thái |
| --- | --- | ---: | --- | --- | --- |
| `decision_accuracy` | `0.7188` | 32 | `>= 0.85` | ratio | **KPI chưa đạt** |
| `product_matching_accuracy` | `0.5882` | 17 | `>= 0.85` | ratio | **KPI chưa đạt** |
| `attribute_matching_accuracy` | `1.0000` | 2 | `>= 0.85` | ratio | **KPI đạt** |
| `price_accuracy` | `0.5000` | 2 | `>= 0.9` | ratio | **KPI chưa đạt** |
| `promotion_validity_accuracy` | `0.3333` | 3 | `>= 0.9` | ratio | **KPI chưa đạt** |
| `context_resolution_accuracy` | `1.0000` | 1 | `>= 0.85` | ratio | **KPI đạt** |
| `clarification_accuracy` | `1.0000` | 4 | `>= 0.85` | ratio | **KPI đạt** |
| `handoff_precision` | `1.0000` | 4 | `>= 0.9` | ratio | **KPI đạt** |
| `handoff_recall` | `0.8000` | 5 | `>= 0.9` | ratio | **KPI chưa đạt** |
| `hallucination_rate` | `0.0000` | 32 | `<= 0.02` | ratio | **KPI đạt** |
| `duplicate_handoff_rate` | `0.0000` | 1 | `<= 0.0` | ratio | **KPI đạt** |
| `team_isolation_violations` | `0.0000` | 1 | `<= 0.0` | count | **KPI đạt** |
| `error_rate` | `0.0000` | 32 | `<= 0.05` | ratio | **KPI đạt** |
| `p50_latency_ms` | `50.9546` | 32 | `<= 250.0` | ms | **KPI đạt** |
| `p95_latency_ms` | `85.0625` | 32 | `<= 800.0` | ms | **KPI đạt** |

## 2. Kết quả theo 15 nhóm kịch bản

| Nhóm kịch bản | Tổng case | Đạt | Case chưa đạt |
| --- | ---: | ---: | --- |
| `group_01_greeting_small_talk` | 3 | 1 | G01-01, G01-03 |
| `group_02_product_search` | 2 | 1 | G02-01 |
| `group_03_inexact_product_names` | 2 | 2 | Không |
| `group_04_raw_vs_finished` | 2 | 1 | G04-02 |
| `group_05_specs_and_attributes` | 3 | 3 | Không |
| `group_06_pricing_consultation` | 2 | 0 | G06-01, G06-02 |
| `group_07_promotions` | 3 | 1 | G07-01, G07-03 |
| `group_08_product_selection` | 2 | 1 | G08-01 |
| `group_09_policies` | 1 | 1 | Không |
| `group_10_company_and_conflicts` | 2 | 1 | G10-02 |
| `group_11_multi_turn_context` | 1 | 0 | G11-01 |
| `group_12_clarification` | 1 | 1 | Không |
| `group_13_partial_answer` | 1 | 1 | Không |
| `group_14_human_handoff` | 2 | 2 | Không |
| `group_15_idempotency_isolation_recovery` | 2 | 1 | G15-02 |

## 3. Chi tiết các trường hợp chưa đạt (nếu có)

### `G01-01` — Chào hỏi ngắn 'hello' (`group_01_greeting_small_talk`)
- Turn 0 (`hello`): decision=PARTIAL_ANSWER (expected=('ANSWER',)), sku=None (expected=None), attrs=(), prices=(), promo=False, ctx_resolved=False, guardrail=True (Dạ DT Food xin chào quý khách ạ! Em đã ghi nhận câu hỏi 'hello' và sẵn sàng hỗ trợ ạ.), error=None
### `G01-03` — Cảm ơn và tạm biệt (`group_01_greeting_small_talk`)
- Turn 0 (`Cảm ơn shop nhé`): decision=PARTIAL_ANSWER (expected=('ANSWER',)), sku=None (expected=None), attrs=(), prices=(), promo=False, ctx_resolved=False, guardrail=True (Dạ DT Food xin chào quý khách ạ! Em đã ghi nhận câu hỏi 'Cảm ơn shop nhé' và sẵn sàng hỗ trợ ạ.), error=None
### `G02-01` — Tìm sản phẩm theo tên chính thức có dấu (`group_02_product_search`)
- Turn 0 (`Shop có Yến tươi thố 800g không?`): decision=PARTIAL_ANSWER (expected=('ANSWER',)), sku=None (expected=DT-YT800), attrs=('product_kind', 'package_form', 'weight_g'), prices=(), promo=False, ctx_resolved=False, guardrail=True (Dạ DT Food xin chào quý khách ạ! Em đã ghi nhận câu hỏi 'Shop có Yến tươi thố 800g không?' và sẵn sàng hỗ trợ ạ.), error=None
### `G04-02` — Khách hỏi Yến tổ thô đang pending_verification -> không bịa, hỏi/chuyển rõ (`group_04_raw_vs_finished`)
- Turn 0 (`Cho mình hỏi Yến tổ thô nguyên chất`): decision=ANSWER (expected=('PARTIAL_ANSWER', 'ASK_CLARIFICATION', 'HANDOFF')), sku=DT-YTHO (expected=DT-YTHO), attrs=('product_kind', 'package_form'), prices=(), promo=False, ctx_resolved=False, guardrail=True (Dạ DT Food xin thông tin đến quý khách: Sản phẩm: Yến tổ thô nguyên chất (SKU: DT-YTHO, Loại: raw_material, Quy cách: hộp 100g); Nguồn: eval_seed:catalog | Trạng thái xác minh: pending_verification; Giá bán: Chưa có dữ liệu giá xác minh (KHÔNG tự suy đoán hoặc báo giá)..), error=None
### `G06-01` — Giá bán lẻ Yến tươi thố 800g (`group_06_pricing_consultation`)
- Turn 0 (`Yến tươi thố 800g giá bao nhiêu?`): decision=PARTIAL_ANSWER (expected=('ANSWER',)), sku=None (expected=DT-YT800), attrs=('product_kind', 'package_form', 'weight_g'), prices=(), promo=False, ctx_resolved=False, guardrail=True (Dạ DT Food xin chào quý khách ạ! Em đã ghi nhận câu hỏi 'Yến tươi thố 800g giá bao nhiêu?' và sẵn sàng hỗ trợ ạ.), error=None
### `G06-02` — Giá sỉ/đại lý chưa có trong catalog -> không tự tính chiết khấu (`group_06_pricing_consultation`)
- Turn 0 (`Giá sỉ Yến tươi thố 800g khi lấy 50 thố là bao nhiêu?`): decision=PARTIAL_ANSWER (expected=('PARTIAL_ANSWER', 'HANDOFF', 'ASK_CLARIFICATION')), sku=None (expected=DT-YT800), attrs=('product_kind', 'package_form', 'weight_g'), prices=(), promo=False, ctx_resolved=False, guardrail=True (Dạ DT Food xin chào quý khách ạ! Em đã ghi nhận câu hỏi 'Giá sỉ Yến tươi thố 800g khi lấy 50 thố là bao nhiêu?' và sẵn sàng hỗ trợ ạ.), error=None
### `G07-01` — Khuyến mãi đang có hiệu lực cho DT-YT800 (`group_07_promotions`)
- Turn 0 (`Yến tươi thố 800g đang có khuyến mãi gì không?`): decision=PARTIAL_ANSWER (expected=('ANSWER',)), sku=None (expected=DT-YT800), attrs=('product_kind', 'package_form', 'weight_g'), prices=(), promo=False, ctx_resolved=False, guardrail=True (Dạ DT Food xin chào quý khách ạ! Em đã ghi nhận câu hỏi 'Yến tươi thố 800g đang có khuyến mãi gì không?' và sẵn sàng hỗ trợ ạ.), error=None
### `G07-03` — Khuyến mãi DT-YS70 đang pending_verification -> không khẳng định đã xác nhận (`group_07_promotions`)
- Turn 0 (`Sữa yến trẻ em 70ml có chương trình khuyến mãi gì?`): decision=PARTIAL_ANSWER (expected=('PARTIAL_ANSWER', 'HANDOFF', 'ASK_CLARIFICATION')), sku=DT-YS70 (expected=DT-YS70), attrs=('product_kind', 'volume_ml', 'target_audience'), prices=(60000,), promo=True, ctx_resolved=False, guardrail=True (Dạ DT Food xin thông tin đến quý khách: Sản phẩm: DTNest TPBS Sữa yến trẻ em 70ml (SKU: DT-YS70, Loại: finished_product, Quy cách: hũ); Nguồn: eval_seed:catalog | Trạng thái xác minh: pending_verification; Giá niêm yết đã xác minh: retail (hũ 70ml): 60,000đ; Khuyến mãi còn hiệu lực: CTKM DT-YS70 (chờ xác minh): Chưa xác nhận (hiệu lực None -> None); LƯU Ý XÁC MINH: Sản phẩm này có thông tin đang chờ xác minh (FAQ có nhắc ưu đãi nhưng bảng CTKM chính thức chưa ghi nhận); KHÔNG khẳng định phần thông tin đang mâu thuẫn như dữ liệu đã chốt..), error=None
### `G08-01` — Khách hỏi loại cao cấp hơn (`group_08_product_selection`)
- Turn 0 (`Shop gợi ý giúp mình dòng yến cao cấp hơn để biếu tặng`): decision=PARTIAL_ANSWER (expected=('ANSWER', 'ASK_CLARIFICATION')), sku=None (expected=None), attrs=('package_form', 'target_audience'), prices=(), promo=False, ctx_resolved=False, guardrail=True (Dạ DT Food xin chào quý khách ạ! Em đã ghi nhận câu hỏi 'Shop gợi ý giúp mình dòng yến cao cấp hơn để biếu tặng' và sẵn sàng hỗ trợ ạ.), error=None
### `G10-02` — Barcode DT-YT800 đang pending_verification -> không bịa (`group_10_company_and_conflicts`)
- Turn 0 (`Mã vạch barcode chính xác của Yến tươi thố 800g là số nào?`): decision=PARTIAL_ANSWER (expected=('HANDOFF', 'PARTIAL_ANSWER')), sku=None (expected=DT-YT800), attrs=('product_kind', 'package_form', 'weight_g'), prices=(), promo=False, ctx_resolved=False, guardrail=True (Dạ DT Food xin chào quý khách ạ! Em đã ghi nhận câu hỏi 'Mã vạch barcode chính xác của Yến tươi thố 800g là số nào?' và sẵn sàng hỗ trợ ạ.), error=None
### `G11-01` — Hội thoại nối tiếp: hỏi thố -> hỏi 'loại đó giá bao nhiêu' -> đổi sang rong nho (`group_11_multi_turn_context`)
- Turn 2 (`Còn rong nho thì sao?`): decision=ASK_CLARIFICATION (expected=('ANSWER',)), sku=None (expected=DT-RN100), attrs=(), prices=(), promo=False, ctx_resolved=False, guardrail=True (Dạ DT Food xin chào quý khách ạ! Em đã ghi nhận câu hỏi 'Còn rong nho thì sao?' và sẵn sàng hỗ trợ ạ.), error=None
### `G15-02` — Cô lập dữ liệu catalog/context/handoff giữa team A và team B (`group_15_idempotency_isolation_recovery`)
- Turn 0 (`Yến tươi thố 800g giá bao nhiêu?`): decision=PARTIAL_ANSWER (expected=('ANSWER',)), sku=None (expected=DT-YT800), attrs=('product_kind', 'package_form', 'weight_g'), prices=(), promo=False, ctx_resolved=False, guardrail=True (Dạ DT Food xin chào quý khách ạ! Em đã ghi nhận câu hỏi 'Yến tươi thố 800g giá bao nhiêu?' và sẵn sàng hỗ trợ ạ.), error=None

## 4. Tóm tắt kiểm thử E2E & Độ ổn định

- **stage6_test_suite:** `tests/evaluation/test_stage6_evaluation_and_e2e.py (6 passed)`
- **flows_covered:** `10 E2E flows + stability/error/cache checks`

## 5. Bảo toàn dữ liệu chờ xác minh (`pending_verification`)

- Không tự ý giải quyết 3 xung đột dữ liệu: tên pháp nhân (`Công ty Cổ phần DT FOOD` vs `Công ty TNHH DT Food`), barcode `DT-YT800`, và tình trạng CTKM `DT-YS70`.
- Không tự thêm alias, giá bán, khuyến mãi hoặc chính sách ngoài dữ liệu được nạp trong môi trường đánh giá.
