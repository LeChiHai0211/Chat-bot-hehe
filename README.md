# DT Chatbot API

Multi-team RAG & AI Chatbot service powered by **FastAPI**, **LangChain**, **Groq**, **FAISS**, and **SQLite**, with optional **Facebook Messenger**, **Google Sheets**, and **Cloudflare Tunnel** deployment.

Dịch vụ Chatbot AI & RAG đa nhóm (multi-team) hỗ trợ quản lý tri thức (CRUD Knowledge API), lưu trữ lịch sử hội thoại theo người dùng/phiên chat, và triển khai nhanh qua Docker Compose + Cloudflare Tunnel.

---

## 1. Architecture / Kiến trúc hệ thống

- **API Layer (`app/routers/`)**:
  - `GET /`, `GET /health` — Service info & container health check.
  - `/v1/knowledge` — Team-scoped Knowledge CRUD (`prompt`, `document`, `faq`, `policy`).
  - `/v1/chat`, `/v1/conversations/{conversation_id}` — Conversational RAG endpoint & history lookup.
  - `/webhook`, `/webhook/messenger` *(optional, `ENABLE_MESSENGER=true`)* — Facebook Messenger webhook.
- **Core Services (`app/services/`)**:
  - `Database` (`app/db.py`) — Thread-safe SQLite (WAL mode) storing `knowledge_items` and `chat_messages` isolated by `team_id`.
  - `RAGService` (`app/services/rag_service.py`) — Per-team FAISS vector indices built with `RecursiveCharacterTextSplitter` and `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` (cached in `storage/hf_cache` / `storage/faiss/<team_id>`).
  - `KnowledgeService` (`app/services/knowledge_service.py`) — Knowledge CRUD, automatic FAISS re-indexing on non-prompt changes, and startup seeding from `data/` for `DEFAULT_TEAM_ID`.
  - `ChatService` (`app/services/chat_service.py`) — Combines active team `prompt` entries, per-team RAG search, optional Google Sheets order tool (`ENABLE_GOOGLE_SHEET=true`), Groq or OpenAI-compatible `/v1/chat/completions` LLM backend, and per-conversation locking/history.

---

## 2. LLM Backends (Groq & Self-Hosted OpenAI-Compatible) / Cấu hình LLM

The service supports both **Groq** (`LLM_PROVIDER=groq`, default) and any **OpenAI-compatible `/v1/chat/completions`** server (`LLM_PROVIDER=openai_compatible`, e.g., vLLM, SGLang, Ollama, LM Studio):

| Variable | Default | Description |
| --- | --- | --- |
| `LLM_PROVIDER` | `groq` | `groq` or `openai_compatible` (`openai` alias) |
| `GROQ_API_KEY` / `GROQ_MODEL` | `""` / `qwen/qwen3.8-27b` | Groq API credentials & model (when `LLM_PROVIDER=groq`) |
| `LLM_BASE_URL` | `""` | Endpoint URL, e.g. `http://your-vps:8000/v1` or `http://your-vps:8000/v1/chat/completions` (auto-normalized) |
| `LLM_API_KEY` | `""` | Optional bearer key for the OpenAI-compatible server (falls back safely if empty) |
| `LLM_MODEL` | `""` | Model name served by your endpoint (e.g. `Qwen3-VL-4B`) |
| `LLM_TEMPERATURE` | `None` | Optional temperature override (falls back to `GROQ_TEMPERATURE`) |
| `LLM_MAX_TOKENS` | `None` | Optional max tokens override (falls back to `GROQ_MAX_TOKENS`) |
| `LLM_USE_TOOL_CALLING` | `true` | `true`: LangChain tool-calling agent; `false`: direct RAG context injection into prompt |

> **Tip for small self-hosted models (e.g. `Qwen3-VL 4B`):** Set `LLM_USE_TOOL_CALLING=false` so retrieved FAISS knowledge is injected directly into the system/user prompt without requiring native function/tool-calling support from the model.

Example `.env` snippet for a self-hosted VPS model:

```env
LLM_PROVIDER=openai_compatible
LLM_BASE_URL=http://your-vps:8000/v1/chat/completions
LLM_API_KEY=
LLM_MODEL=Qwen3-VL-4B
LLM_TEMPERATURE=0.3
LLM_MAX_TOKENS=2000
LLM_USE_TOOL_CALLING=false
```

---

## 3. Team App Key Authentication / Xác thực theo Team

Configure `APP_API_KEYS` in `.env` using either format:

- Comma-separated: `APP_API_KEYS=dtfood:dtfood-app-key-2026,team2:team2-key`
- JSON object: `APP_API_KEYS={"dtfood":"dtfood-app-key-2026"}`

Clients pass the team key in either header:

- `Authorization: Bearer <app_api_key>`
- `X-API-Key: <app_api_key>`

Behavior:
- `/v1/knowledge*` **always requires** a valid team API key (`401` if missing, `403` if invalid). Each team only sees and modifies its own knowledge items.
- `/v1/chat` and `/v1/conversations/{id}` use the authenticated team if a key is provided; if omitted and `REQUIRE_AUTH_FOR_CHAT=false` (default), requests route to `DEFAULT_TEAM_ID` (e.g. `dtfood`). Set `REQUIRE_AUTH_FOR_CHAT=true` to enforce keys on chat routes as well.

---

## 4. Knowledge CRUD API (`/v1/knowledge`)

Supported `item_type` values: `prompt`, `document`, `faq`, `policy`.
- Items with `item_type: "prompt"` are injected into the team's system prompt.
- Items with `item_type` in `["document", "faq", "policy"]` are indexed into the team's FAISS vector store whenever created, updated, or deleted.

| Method | Endpoint | Description |
| --- | --- | --- |
| `GET` | `/v1/knowledge` | List team items (`item_type`, `search`, `is_active`, `limit`, `offset`) |
| `POST` | `/v1/knowledge` | Create a knowledge item (`201 Created`) |
| `GET` | `/v1/knowledge/{knowledge_id}` | Get a single item by ID |
| `PUT` | `/v1/knowledge/{knowledge_id}` | Update title, content, type, tags, or `is_active` |
| `DELETE` | `/v1/knowledge/{knowledge_id}` | Delete item and sync FAISS index |

Example:

```bash
# List knowledge items
curl -H "Authorization: Bearer dtfood-app-key-2026" \
  "http://localhost:8000/v1/knowledge"

# Create a FAQ item
curl -X POST "http://localhost:8000/v1/knowledge" \
  -H "Authorization: Bearer dtfood-app-key-2026" \
  -H "Content-Type: application/json" \
  -d '{
    "title": "Chính sách giao hàng",
    "content": "DT Food giao hàng toàn quốc từ 2-4 ngày làm việc.",
    "item_type": "faq",
    "category": "shipping",
    "tags": ["giao-hang"]
  }'
```

---

## 5. Chat API (`/v1/chat`)

| Method | Endpoint | Description |
| --- | --- | --- |
| `POST` | `/v1/chat` | Send a question and receive RAG + LLM answer with sources |
| `GET` | `/v1/conversations/{conversation_id}?user_id=...` | Fetch saved conversation history |

Request body (`POST /v1/chat`):

```json
{
  "user_id": "khach_01",
  "conversation_id": "conv_01",
  "question": "DT Food có những sản phẩm nào nổi bật?"
}
```

- Blank `user_id` defaults to `"anonymous"`.
- Blank `conversation_id` generates a new UUID.
- Empty/whitespace `question` returns `422 Unprocessable Entity`.

Example:

```bash
curl -X POST "http://localhost:8000/v1/chat" \
  -H "Content-Type: application/json" \
  -d '{"user_id":"u1","conversation_id":"c1","question":"Xin chào, shop bán gì?"}'
```

---

## 6. Local Development / Chạy cục bộ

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

## 7. Docker Compose & Cloudflare Tunnel

### Quick Tunnel (tự động cấp URL công khai `*.trycloudflare.com`)

```bash
# Build and start API + Cloudflare Quick Tunnel
docker compose up -d --build

# Check container health
docker compose ps

# Get the generated public HTTPS URL
docker compose logs cloudflared | grep trycloudflare.com
```

### Named Tunnel (Production / Domain cố định)

1. Create a tunnel in Cloudflare Zero Trust (`Networks -> Tunnels`) pointing to `http://api:8000`.
2. Set `CLOUDFLARE_TUNNEL_TOKEN=...` in `.env`.
3. Start with the `named-tunnel` profile (stop quick tunnel if not needed):

```bash
docker compose --profile named-tunnel up -d --build api cloudflared-named
```

Persistent SQLite DB, FAISS indices, and HuggingFace model cache are stored in the `chatbot_storage` Docker volume mounted at `/app/storage`.
