"""Application configuration and API key parsing."""

from __future__ import annotations

import json
from functools import lru_cache

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime settings loaded from environment variables and .env."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "DT Chatbot API"
    app_env: str = "production"
    host: str = "0.0.0.0"
    port: int = 8000

    app_api_keys: str = ""
    app_api_key: str = ""
    default_team_id: str = "dtfood"
    require_auth_for_chat: bool = False

    groq_api_key: str = ""
    groq_model: str = "qwen/qwen3.8-27b"
    groq_temperature: float = 0.3
    groq_max_tokens: int = 700

    llm_provider: str = "groq"
    llm_base_url: str = ""
    llm_api_key: str = ""
    llm_model: str = ""
    llm_temperature: float | None = None
    llm_max_tokens: int | None = None
    llm_use_tool_calling: bool = True

    embedding_provider: str = "gemini"
    embedding_model: str = "gemini-embedding-001"
    embedding_api_key: str = ""
    embedding_base_url: str = ""
    embedding_timeout_seconds: float = 20.0
    gemini_api_key: str = ""
    hf_token: str = ""

    storage_dir: str = "storage"
    db_path: str = "storage/chatbot.db"
    faiss_dir: str = "storage/faiss"
    data_dir: str = "data"
    seed_on_startup: bool = True
    warmup_on_startup: bool = True

    rag_top_k: int = 4
    rag_max_context_chars: int = 3200
    chat_history_limit: int = 10
    chat_history_ttl_hours: float = 6.0

    first_time_greeting_text: str = (
        "Dạ em chào anh/chị ạ! Em là Trợ lý AI của Siêu Thị DT, rất vui được hỗ trợ anh/chị. "
        "Anh/chị đang cần tư vấn sản phẩm hay thông tin gì ạ?"
    )
    first_time_greeting_with_question_text: str = (
        "Dạ em chào anh/chị ạ! Em là Trợ lý AI của Siêu Thị DT, rất vui được hỗ trợ anh/chị. "
        "Em đã nhận được tin nhắn và đang kiểm tra thông tin trả lời anh/chị ngay ạ!"
    )

    enable_messenger: bool = False
    page_access_token: str = ""
    verify_token: str = ""
    messenger_app_secret: str = ""

    cors_origins: str = "*"

    enable_google_sheet: bool = False
    google_sheet_id: str = ""
    google_credentials_path: str = "credentials.json"
    google_credentials_json: str = ""
    google_support_sheet_name: str = "Cần hỗ trợ"
    escalation_cooldown_minutes: int = 30

    @field_validator("embedding_provider")
    @classmethod
    def normalize_embedding_provider(cls, value: str) -> str:
        normalized = (value or "").strip().lower()
        aliases = {
            "openai": "openai_compatible",
            "hf": "huggingface",
            "disabled": "none",
            "off": "none",
            "bm25": "none",
        }
        normalized = aliases.get(normalized, normalized)
        return normalized or "gemini"

    def resolved_embedding_api_key(self) -> str:
        """Return the effective API key for the configured embedding provider."""
        explicit = self.embedding_api_key.strip()
        if explicit:
            return explicit
        if self.embedding_provider == "gemini":
            return self.gemini_api_key.strip()
        if self.embedding_provider == "huggingface":
            return self.hf_token.strip()
        return ""

    def resolved_embedding_model(self) -> str:
        """Return the effective embedding model name for the configured provider."""
        provider_defaults = {
            "gemini": "gemini-embedding-001",
            "openai_compatible": "text-embedding-3-small",
            "huggingface": "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
        }
        explicit = self.embedding_model.strip()
        if "embedding_model" in self.model_fields_set and explicit:
            return explicit
        return provider_defaults.get(
            self.embedding_provider,
            explicit or "gemini-embedding-001",
        )

    @field_validator("llm_provider")
    @classmethod
    def normalize_llm_provider(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized == "openai":
            return "openai_compatible"
        return normalized or "groq"

    def normalized_llm_base_url(self) -> str:
        """Normalize an OpenAI-compatible base URL by stripping trailing slash and /chat/completions."""
        url = self.llm_base_url.strip().rstrip("/")
        suffix = "/chat/completions"
        if url.lower().endswith(suffix):
            url = url[: -len(suffix)].rstrip("/")
        return url

    def parse_cors_origins(self) -> list[str]:
        """Parse comma-separated CORS origins, defaulting to wildcard if empty."""
        origins = [item.strip() for item in self.cors_origins.split(",") if item.strip()]
        if not origins or "*" in origins:
            return ["*"]
        return origins

    def parse_api_keys(self) -> dict[str, str]:
        """Parse configured team API keys into an ``{api_key: team_id}`` mapping."""
        mapping: dict[str, str] = {}
        raw = self.app_api_keys.strip()

        if raw:
            if raw.startswith("{"):
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    for team_id, key_or_keys in parsed.items():
                        clean_team = str(team_id).strip()
                        if not clean_team:
                            continue
                        if isinstance(key_or_keys, list):
                            for item in key_or_keys:
                                clean_key = str(item).strip()
                                if clean_key:
                                    mapping[clean_key] = clean_team
                        else:
                            clean_key = str(key_or_keys).strip()
                            if clean_key:
                                mapping[clean_key] = clean_team
            else:
                for entry in raw.split(","):
                    entry = entry.strip()
                    if not entry or ":" not in entry:
                        continue
                    team_id, key = entry.split(":", 1)
                    clean_team = team_id.strip()
                    clean_key = key.strip()
                    if clean_team and clean_key:
                        mapping[clean_key] = clean_team

        single_key = self.app_api_key.strip()
        default_team = self.default_team_id.strip() or "dtfood"
        if single_key:
            mapping.setdefault(single_key, default_team)

        return mapping


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings."""
    return Settings()


def reset_settings_cache() -> None:
    """Clear the cached Settings instance (primarily for tests)."""
    get_settings.cache_clear()
