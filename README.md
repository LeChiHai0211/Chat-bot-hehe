# DT Chatbot API

API chatbot AI và RAG đa nhóm (multi-team) viết bằng FastAPI, LangChain và SQLite (WAL). Hệ thống chạy trực tiếp trong Python `venv`, không cần PyTorch hay FAISS (`<= 1.2 GB` dung lượng ổ cứng, `<= 200 MB` RAM RSS), tích hợp Hybrid Search thuần Python (Okapi BM25 + Vector Cosine qua RRF), xác thực SĐT và địa chỉ hành chính Việt Nam offline, Web Chat Widget, Facebook Messenger và đồng bộ Google Sheets.

## Tính năng chính

- Hybrid Search (BM25 tiếng Việt có dấu/không dấu + embedding API qua RRF), tự động hạ cấp về BM25 nếu API embedding lỗi hoặc chưa có key.
- Quản lý tri thức theo từng `team_id` (`prompt`, `document`, `faq`, `policy`) và nạp dữ liệu từ `.docx`, `.pdf`, `.xlsx`, `.txt`, `.md`.
- Bộ nhớ hội thoại đa tầng trong SQLite: lịch sử theo TTL, `SessionState`, `ConversationContext`, `OrderDraft`, kèm kiểm tra SĐT và địa chỉ Việt Nam offline.
- Đa kênh: REST API (`/v1/chat`), Web Widget nhúng (`/widget/embed.js`), Facebook Messenger webhook có hàng đợi gom tin SQLite.
- Vận hành và đồng bộ đơn hàng: ghi Google Sheets qua outbox có replay, endpoint health/readiness/providers và metrics (`p50`/`p95`).

## Chạy nhanh (Quick Start)

Yêu cầu: Python `>= 3.12`.

1. Cài đặt thư viện:

```bash
# Linux VPS (tự chọn uv hoặc python3 -m venv + pip)
./scripts/setup_vps.sh

# Hoặc cài thủ công bằng pip
python3 -m venv .venv
.venv/bin/pip install --no-cache-dir -e .

# Hoặc dùng uv
uv venv .venv && uv sync --no-dev
```

2. Tạo file cấu hình `.env` từ mẫu:

```bash
cp .env.example .env
```

Điền tối thiểu `APP_API_KEYS` và `GROQ_API_KEY`. Để bật Hybrid Search bằng `gemini-embedding-2`, cấu hình thêm:

```env
EMBEDDING_PROVIDER=gemini
EMBEDDING_MODEL=gemini-embedding-2
EMBEDDING_OUTPUT_DIMENSIONALITY=768
GEMINI_API_KEY=your_gemini_api_key
```

3. Khởi chạy server:

```bash
# Linux VPS (mặc định 0.0.0.0:8000, --workers 1, --proxy-headers)
./scripts/run_vps.sh

# Windows PowerShell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1
```

Sau khi chạy:
- Tài liệu và giao diện thử API: `http://localhost:8000/docs`
- Trạng thái hệ thống: `http://localhost:8000/health`, `/health/ready`, `/health/providers`

## Cấu trúc dự án

```text
app/routers/     # Endpoint API (chat, knowledge, ops, widget, health, docs)
app/services/    # RAGService, Embedding clients, ChatService, Consultation, Integrations
app/db.py        # Lớp lưu trữ SQLite (WAL) tách dữ liệu theo team_id
config/          # Quy tắc chính sách (policy_rules.yaml)
data/            # Tài liệu mẫu nạp tự động khi khởi tạo lần đầu
scripts/         # Script cài đặt/chạy VPS và cấu hình Google Sheets
storage/         # Database SQLite và chỉ mục vector theo phiên bản (index.json)
tests/           # Unit test, integration test và kịch bản đánh giá
```

## Cấu hình chính (`.env`)

Xem danh sách đầy đủ và giải thích từng biến trong [.env.example](.env.example). Các biến thường dùng:

| Biến | Mặc định | Mục đích |
| --- | --- | --- |
| `APP_API_KEYS` | `""` | Danh sách API key theo team (`team:key` hoặc JSON `{"team":"key"}`) |
| `REQUIRE_AUTH_FOR_CHAT` | `true` | Bắt buộc API key cho `/v1/chat` |
| `LLM_PROVIDER` | `groq` | `groq` hoặc `openai_compatible` (`openai`) |
| `GROQ_API_KEY` / `GROQ_MODEL` | `""` / `qwen/qwen3.8-27b` | API key và model khi dùng Groq |
| `LLM_BASE_URL` / `LLM_MODEL` | `""` / `""` | Địa chỉ và tên model cho server tương thích OpenAI (vLLM, Ollama, LM Studio) |
| `EMBEDDING_PROVIDER` | `none` | `gemini`, `openai_compatible`, `huggingface`, `huggingface_local`, hoặc `none` (BM25-only) |
| `EMBEDDING_MODEL` | `""` | Model mặc định theo provider (`gemini-embedding-2`, `text-embedding-3-small`, ...) |
| `EMBEDDING_OUTPUT_DIMENSIONALITY` | `None` | Số chiều vector đầu ra (MRL) cho `gemini-embedding-2` (khuyên dùng `768`, `1536`, `3072`) |
| `GEMINI_API_KEY` | `""` | API key Google AI Studio cho embedding và LLM dự phòng |
| `CHAT_HISTORY_LIMIT` / `CHAT_HISTORY_TTL_HOURS` | `10` / `6.0` | Số tin nhắn tối đa và thời gian lưu ngữ cảnh (giờ) gửi cho LLM |
| `ENABLE_GOOGLE_SHEET` / `GOOGLE_SHEET_ID` | `false` / `""` | Bật đồng bộ đơn hàng và phiếu hỗ trợ sang Google Sheets |
| `ENABLE_MESSENGER` / `MESSENGER_APP_SECRET` | `false` / `""` | Bật webhook Facebook Messenger và xác minh chữ ký `X-Hub-Signature-256` |

## Xác thực và API chính

Gửi key của team qua header `Authorization: Bearer <app_api_key>` hoặc `X-API-Key: <app_api_key>` (hoặc nhập trực tiếp trong `/docs`).

| Nhóm | Endpoint | Mô tả |
| --- | --- | --- |
| Hệ thống | `GET /health`, `/health/ready`, `/health/providers` | Kiểm tra sống, sẵn sàng và trạng thái provider |
| Chat | `POST /v1/chat` | Gửi tin nhắn tư vấn, nhận câu trả lời và nguồn RAG |
| Hội thoại | `GET /v1/conversations/{conversation_id}?user_id=...` | Lấy lịch sử hội thoại đã lưu |
| Tri thức | `GET/POST/PUT/DELETE /v1/knowledge` | CRUD `prompt`, `document`, `faq`, `policy` (hỗ trợ `?sync_index=false` khi nạp hàng loạt) |
| Chỉ mục | `POST /v1/knowledge/reindex` | Rebuild lại chỉ mục vector và BM25 cho team |
| Đơn hàng & Ops | `GET /v1/orders`, `POST /v1/orders/outbox/{id}/replay`, `GET /v1/metrics`, `GET /v1/queue/status` | Theo dõi đơn hàng, gửi lại bản ghi outbox lỗi, xem metrics và hàng đợi |
| Widget | `POST/GET/PUT/DELETE /v1/widgets`, `GET /widget/embed.js` | Quản lý cấu hình widget và nhúng popup chat |
| Messenger | `GET/POST /webhook`, `/webhook/messenger` | Xác minh và nhận sự kiện từ Facebook Messenger |

## Web Widget và Google Sheets

### Web Widget

Tạo widget bằng `POST /v1/widgets` (kèm `allowed_origins` khi chạy production) để lấy `widget_key` dạng `wgt_...`, sau đó nhúng vào website:

```html
<script src="https://your-api-domain.com/widget/embed.js" data-widget-key="wgt_your_public_widget_key" defer></script>
```

Không đặt `APP_API_KEYS` trong HTML hoặc JavaScript phía trình duyệt. `widget_key` chỉ có quyền gọi các endpoint công khai của widget (`/v1/widget/*`). Giao diện lập trình trên trình duyệt (`window.DTChatWidget`) hỗ trợ: `open()`, `close()`, `toggle()`, `reset()`, `send(text)`, `isOpen()` và `destroy()`.

### Google Sheets

1. Sao chép `credentials.json.example` thành `credentials.json` và điền khóa Service Account (hoặc đặt JSON/base64 vào biến `GOOGLE_CREDENTIALS_JSON`).
2. Chia sẻ file Google Sheet (`GOOGLE_SHEET_ID`) với quyền **Editor** cho `client_email` trong file key.
3. Đặt `ENABLE_GOOGLE_SHEET=true` và `GOOGLE_SHEET_ID=...` trong `.env`.
4. Chạy helper để tự cấu hình hai tab `DonHang` và `Cần hỗ trợ` cùng các cột cần thiết:

```bash
.venv/bin/python scripts/setup_google_sheet.py
```

## Triển khai VPS và kiểm thử

Luôn chạy với `--workers 1` để SQLite WAL, rate limiter trong bộ nhớ và cache RAG dùng chung trong một tiến trình.

Ví dụ unit file `systemd` (`/etc/systemd/system/chat-bot-2.service`):

```ini
[Unit]
Description=DT Chatbot API
After=network.target

[Service]
Type=simple
User=www-data
WorkingDirectory=/opt/chat-bot-2
EnvironmentFile=/opt/chat-bot-2/.env
ExecStart=/opt/chat-bot-2/scripts/run_vps.sh
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```

Kích hoạt dịch vụ:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now chat-bot-2
sudo systemctl status chat-bot-2
```

Chạy bộ kiểm thử:

```bash
# Windows PowerShell
.\.venv\Scripts\pytest.exe -q

# Linux / uv
.venv/bin/pytest -q
# hoặc: uv run pytest -q
```
