"""Pydantic request and response schemas."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator

KnowledgeType = Literal["prompt", "document", "faq", "policy"]
EscalationReason = Literal["human_request", "complaint", "uncertain"]


def _require_non_empty(value: str, field_name: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{field_name} must not be empty")
    return cleaned


class KnowledgeCreate(BaseModel):
    """Payload to create a team knowledge item."""

    title: str
    content: str
    item_type: KnowledgeType = "document"
    category: str = ""
    tags: list[str] = Field(default_factory=list)
    source: str = "manual"
    is_active: bool = True

    @field_validator("title")
    @classmethod
    def validate_title(cls, value: str) -> str:
        return _require_non_empty(value, "title")

    @field_validator("content")
    @classmethod
    def validate_content(cls, value: str) -> str:
        return _require_non_empty(value, "content")

    @field_validator("category", "source")
    @classmethod
    def strip_text(cls, value: str) -> str:
        return value.strip()

    @field_validator("tags")
    @classmethod
    def clean_tags(cls, value: list[str]) -> list[str]:
        return [tag.strip() for tag in value if tag and tag.strip()]


class KnowledgeUpdate(BaseModel):
    """Payload to partially or fully update a team knowledge item."""

    title: str | None = None
    content: str | None = None
    item_type: KnowledgeType | None = None
    category: str | None = None
    tags: list[str] | None = None
    source: str | None = None
    is_active: bool | None = None

    @field_validator("title")
    @classmethod
    def validate_title(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _require_non_empty(value, "title")

    @field_validator("content")
    @classmethod
    def validate_content(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _require_non_empty(value, "content")

    @field_validator("category", "source")
    @classmethod
    def strip_optional_text(cls, value: str | None) -> str | None:
        return value.strip() if value is not None else None

    @field_validator("tags")
    @classmethod
    def clean_optional_tags(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        return [tag.strip() for tag in value if tag and tag.strip()]


class KnowledgeResponse(BaseModel):
    """Serialized knowledge item returned by the API."""

    id: str
    team_id: str
    title: str
    content: str
    item_type: KnowledgeType
    category: str
    tags: list[str]
    source: str
    is_active: bool
    created_at: str
    updated_at: str


class KnowledgeListResponse(BaseModel):
    """Paginated list of knowledge items."""

    team_id: str
    total: int
    limit: int
    offset: int
    items: list[KnowledgeResponse]


class DeleteResponse(BaseModel):
    """Deletion confirmation payload."""

    deleted: bool = True
    id: str


class ChatRequest(BaseModel):
    """Chat endpoint request body."""

    user_id: str = ""
    conversation_id: str = ""
    question: str

    @field_validator("user_id", "conversation_id")
    @classmethod
    def strip_ids(cls, value: str) -> str:
        return value.strip()

    @field_validator("question")
    @classmethod
    def validate_question(cls, value: str) -> str:
        return _require_non_empty(value, "question")


class ChatSource(BaseModel):
    """Knowledge source referenced while answering a chat turn."""

    id: str
    title: str
    item_type: str


class ChatResponse(BaseModel):
    """Chat endpoint response body."""

    user_id: str
    conversation_id: str
    team_id: str
    welcome_message: str | None = None
    answer: str
    sources: list[ChatSource] = Field(default_factory=list)
    created_at: str
    escalated: bool = False
    escalation_reason: EscalationReason | None = None
    handoff_id: str | None = None
    handoff_status: str | None = None
    handoff_taken_over: bool = False


class ConversationMessage(BaseModel):
    """Single message stored in conversation history."""

    role: str
    content: str
    created_at: str


class ConversationHistoryResponse(BaseModel):
    """Conversation history returned for a user/conversation."""

    team_id: str
    user_id: str
    conversation_id: str
    messages: list[ConversationMessage]
