# DT Chatbot API

Multi-team RAG & AI Chatbot service powered by **FastAPI**, **LangChain**, **Groq**, **FAISS + BM25 (RRF)**, and **SQLite**, with offline Vietnamese phone/address validation, **Facebook Messenger**, **Google Sheets**, and **Cloudflare Tunnel** deployment.

Dịch vụ Chatbot AI & RAG đa nhóm (multi-team) hỗ trợ quản lý tri thức (CRUD Knowledge API), tìm kiếm lai BM25 + FAISS RRF, xác thực SĐT & địa chỉ hành chính Việt Nam offline, lưu lịch sử hội thoại theo người dùng/phiên chat và triển khai nhanh qua Docker Compose + Cloudflare Tunnel.

---

## 1. Architecture / Kiến trúc hệ thống

- **API Layer (`app/routers/`)**:
  - `GET /`, `GET /health`, `GET /health/ready`, `GET /health/providers` — Service info, liveness, readiness (DB/FAISS/workers), and non-sensitive provider capabilities.
  - `/v1/knowledge` (`GET`, `POST`, `PUT`, `DELETE`, `POST /v1/knowledge/reindex`) — Team-scoped Knowledge CRUD (`prompt`, `document`, `faq`, `policy`) with optional `?sync_index=false` for batch imports.
  - `/v1/chat`, `/v1/conversations/{conversation_id}` — Conversational RAG endpoint (with first-time `welcome_message`, history TTL, small-talk handling, and anti-echo guardrails) & history lookup.
  - `/v1/queue/status`, `/v1/metrics`, `/v1/orders`, `/v1/orders/outbox/{id}/replay`, `/v1/auth/keys*` — Team-authenticated operations, reconciliation, metrics (`p50`/`p95`), and hashed API key management.
  - `/webhook`, `/webhook/messenger` *(optional, `ENABLE_MESSENGER=true`)* — Facebook Messenger webhook with `X-Hub-Signature-256` HMAC verification (`MESSENGER_APP_SECRET`) backed by SQLite persistent queue (`messenger_queue`).
- **Enterprise & Local-First Guide:** See [docs/ENTERPRISE_UPGRADE.md](docs/ENTERPRISE_UPGRADE.md) for local-first setup, backup/restore, worker operations, SQLite single-instance limits, and paid provider/PostgreSQL/Redis migration paths.
- **Core Services (`app/services/`)**:
  - `Database` (`app/db.py`) — Thread-safe SQLite (WAL mode) storing `knowledge_items` and `chat_messages` isolated by `team_id`, with TTL filtering (`CHAT_HISTORY_TTL_HOURS`).
  - `RAGService` (`app/services/rag_service.py`) — Per-team hybrid search combining pure-Python Okapi **BM25** (accented + accent-stripped Vietnamese) and **FAISS** vector search via **Reciprocal Rank Fusion (RRF)**, phonetic/fuzzy typo correction, lazy index rebuild, and startup warm-up (`WARMUP_ON_STARTUP=true`).
  - `KnowledgeService` (`app/services/knowledge_service.py`) — Knowledge CRUD, structure-aware DOCX table extraction and per-row Excel FAQ ingestion, automatic index sync, and startup seeding from `data/` for `DEFAULT_TEAM_ID`.
  - `Validators` (`app/services/validators.py`) — Offline Vietnamese mobile carrier phone validator (`validate_phone_number`) and 63/34-province administrative address validator (`validate_address`) backed by `app/data/vn_admin_divisions.json.gz`, exposed as `validate_order_info`.
  - `ChatService` (`app/services/chat_service.py`) — Combines active team `prompt` entries, query rewriting for follow-ups, hybrid RAG, `validate_order_info`, optional Google Sheets order tool (`ENABLE_GOOGLE_SHEET=true`), Groq or OpenAI-compatible LLM backend, and per-conversation locking/history.

---

## 2. LLM, Embedding & Behavior Config / Cấu hình hệ thống

The service supports both **Groq** (`LLM_PROVIDER=groq`, default) and any **OpenAI-compatible `/v1/chat/completions`** server (`LLM_PROVIDER=openai_compatible`, e.g., vLLM, SGLang, Ollama, LM Studio):

| Variable | Default | Description |
| --- | --- | --- |
| `LLM_PROVIDER` | `groq` | `groq` or `openai_compatible` (`openai` alias) |
| `GROQ_API_KEY` / `GROQ_MODEL` | `""` / `qwen/qwen3.8-27b` | Groq API credentials & model (when `LLM_PROVIDER=groq`) |
| `LLM_BASE_URL` | `""` | Endpoint URL, e.g. `http://your-vps:8000/v1` or `http://your-vps:8000/v1/chat/completions` |
| `LLM_API_KEY` | `""` | Optional bearer key for the OpenAI-compatible server |
| `LLM_MODEL` | `""` | Model name served by your endpoint (e.g. `Qwen3-VL-4B`) |
| `LLM_USE_TOOL_CALLING` | `true` | `true`: LangChain tool-calling agent; `false`: direct RAG context injection |
| `EMBEDDING_MODEL` | `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` | Sentence-Transformers model (supports `intfloat/multilingual-e5-*` prefixing) |
| `WARMUP_ON_STARTUP` | `true` | Preload embedding model and default team FAISS/BM25 index on boot |
| `CHAT_HISTORY_LIMIT` / `CHAT_HISTORY_TTL_HOURS` | `10` / `6.0` | Max recent messages & active context window (hours) passed to LLM |
| `CORS_ORIGINS` | `*` | Comma-separated allowed CORS origins |
| `MESSENGER_APP_SECRET` | `""` | Meta App Secret for `X-Hub-Signature-256` webhook verification |

---

## 3. Team App Key Authentication / Xác thực theo Team

Configure `APP_API_KEYS` in `.env` using either format:

- Comma-separated: `APP_API_KEYS=dtfood:dtfood-app-key-2026,team2:team2-key`
- JSON object: `APP_API_KEYS={"dtfood":"dtfood-app-key-2026"}`

Clients pass the team key via `Authorization: Bearer <app_api_key>` or `X-API-Key: <app_api_key>` (also supported via the **Authorize** button in Swagger UI `/docs`):

- `/v1/knowledge*` **always requires** a valid team API key (`401` if missing, `403` if invalid).
- `/v1/chat` and `/v1/conversations/{id}` use the authenticated team if a key is provided; if omitted and `REQUIRE_AUTH_FOR_CHAT=false` (default), requests route to `DEFAULT_TEAM_ID`.

---

## 4. Knowledge CRUD API (`/v1/knowledge`)

Supported `item_type` values: `prompt`, `document`, `faq`, `policy`.
- Items with `item_type: "prompt"` are injected into the team's system prompt.
- Items with `item_type` in `["document", "faq", "policy"]` are indexed into the team's FAISS + BM25 store. Pass `?sync_index=false` on bulk `POST`/`PUT`/`DELETE` calls and run `POST /v1/knowledge/reindex` once at the end.

| Method | Endpoint | Description |
| --- | --- | --- |
| `GET` | `/v1/knowledge` | List team items (`item_type`, `search`, `is_active`, `limit`, `offset`) |
| `POST` | `/v1/knowledge` | Create a knowledge item (`201 Created`, optional `?sync_index=true\|false`) |
| `POST` | `/v1/knowledge/reindex` | Rebuild team FAISS + BM25 index from SQLite |
| `GET` | `/v1/knowledge/{knowledge_id}` | Get a single item by ID |
| `PUT` | `/v1/knowledge/{knowledge_id}` | Update item fields (`?sync_index=true\|false`) |
| `DELETE` | `/v1/knowledge/{knowledge_id}` | Delete item (`?sync_index=true\|false`) |

---

## 5. Chat API (`/v1/chat`)

| Method | Endpoint | Description |
| --- | --- | --- |
| `POST` | `/v1/chat` | Send a question and receive RAG + LLM answer with `welcome_message` (turn 1) and `sources` |
| `GET` | `/v1/conversations/{conversation_id}?user_id=...` | Fetch saved conversation history |

---

## 6. Google Sheets Order Integration / Ghi đơn hàng vào Google Sheet

1. Copy `credentials.json.example` to `credentials.json` and replace its placeholder fields with your real **Google Cloud Service Account JSON key** (from a project with **Google Sheets API** enabled).
2. Share the target Google Sheet (`GOOGLE_SHEET_ID`) as **Editor** with the `client_email` inside `credentials.json`.
3. Create a worksheet tab named **`DonHang`** (exact spelling). Orders append 9 columns:
   `Thời gian | Họ tên | SĐT | Địa chỉ | Sản phẩm | Số lượng | Tổng tiền | Phương thức thanh toán | Trạng thái`
4. Set `ENABLE_GOOGLE_SHEET=true` and `GOOGLE_SHEET_ID=...` in `.env` (and uncomment `- "./credentials.json:/app/credentials.json:ro"` in `docker-compose.yml` if using Docker).

---

## 7. Local Development / Chạy cục bộ

Prerequisites: Python `>=3.12` and [`uv`](https://docs.astral.sh/uv/).

```bash
# 1. Copy env template and configure GROQ_API_KEY / APP_API_KEYS
cp .env.example .env

# 2. Install dependencies
uv sync

# 3. Start API server
uv run uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload

# 4. Run test suite
uv run pytest -v
```

Interactive Swagger docs: `http://localhost:8000/docs`

---

## 8. Docker Compose & Cloudflare Tunnel

```bash
# Build and start API + Cloudflare Quick Tunnel
docker compose up -d --build

# Check container health
docker compose ps

# Named Tunnel (when CLOUDFLARE_TUNNEL_TOKEN is set in .env)
docker compose --profile named-tunnel up -d --build api cloudflared-named
```

Persistent SQLite DB, FAISS indices, and HuggingFace model cache are stored in the `chatbot_storage` Docker volume mounted at `/app/storage`.
