from __future__ import annotations

import hashlib
import math
import re
import sys
from pathlib import Path
from typing import Any, Callable, Sequence

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import pytest
from fastapi.testclient import TestClient
from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.embeddings import Embeddings
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import Runnable
from langchain_core.tools import BaseTool
from pydantic import Field

from app.config import Settings
from app.main import create_app


class FakeDeterministicEmbeddings(Embeddings):
    """Offline deterministic word-hash embeddings for semantic search tests."""

    def __init__(self, dimension: int = 128) -> None:
        self.dimension = dimension

    def _embed(self, text: str) -> list[float]:
        vec = [0.0] * self.dimension
        tokens = re.findall(r"\w+", (text or "").lower())
        if not tokens:
            vec[0] = 1.0
            return vec
        for token in tokens:
            digest = hashlib.sha256(token.encode("utf-8")).digest()
            idx = int.from_bytes(digest[:4], "big") % self.dimension
            vec[idx] += 1.0
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._embed(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._embed(text)


class FakeToolCallingChatModel(BaseChatModel):
    """Fake LangChain BaseChatModel compatible with langchain.agents.create_agent."""

    calls: list[list[BaseMessage]] = Field(default_factory=list)
    bound_tool_names: list[str] = Field(default_factory=list)
    emit_think_tag: bool = False

    @property
    def _llm_type(self) -> str:
        return "fake-tool-calling-chat"

    def bind_tools(
        self,
        tools: Sequence[dict[str, Any] | type | Callable[..., Any] | BaseTool],
        *,
        tool_choice: str | None = None,
        **kwargs: Any,
    ) -> Runnable[Any, AIMessage]:
        self.bound_tool_names = [getattr(t, "name", str(t)) for t in tools]
        return self

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        self.calls.append(list(messages))

        last_human = ""
        for msg in reversed(messages):
            if isinstance(msg, HumanMessage):
                last_human = str(msg.content)
                break

        if (
            "search_team_knowledge" in self.bound_tool_names
            and not isinstance(messages[-1], ToolMessage)
        ):
            ai_msg = AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "search_team_knowledge",
                        "args": {"query": last_human},
                        "id": f"call_{len(self.calls)}",
                    }
                ],
            )
            return ChatResult(generations=[ChatGeneration(message=ai_msg)])

        tool_context = ""
        if isinstance(messages[-1], ToolMessage):
            tool_context = str(messages[-1].content)

        prefix = "<think>internal reasoning</think>\n" if self.emit_think_tag else ""
        answer = f"{prefix}Answer for '{last_human}': {tool_context}".strip()
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=answer))])


@pytest.fixture
def fake_embeddings() -> FakeDeterministicEmbeddings:
    return FakeDeterministicEmbeddings()


@pytest.fixture
def fake_llm() -> FakeToolCallingChatModel:
    return FakeToolCallingChatModel()


@pytest.fixture
def sample_data_dir(tmp_path: Path) -> Path:
    data_dir = tmp_path / "seed_data"
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "products.txt").write_text(
        "Sản phẩm DT Food: Hạt điều rang muối Bình Phước hộp 500g giá 185000 VND.\n"
        "Chính sách giao hàng toàn quốc miễn phí cho đơn từ 500000 VND.",
        encoding="utf-8",
    )
    return data_dir


@pytest.fixture
def make_settings(tmp_path: Path, sample_data_dir: Path):
    def _make(**overrides: Any) -> Settings:
        storage_dir = tmp_path / "storage"
        defaults: dict[str, Any] = {
            "app_env": "test",
            "app_api_keys": '{"dtfood": "key-dtfood", "team_b": "key-team-b"}',
            "default_team_id": "dtfood",
            "require_auth_for_chat": False,
            "groq_api_key": "fake-groq-key",
            "embedding_provider": "none",
            "embedding_api_key": "",
            "embedding_base_url": "",
            "gemini_api_key": "",
            "hf_token": "",
            "storage_dir": str(storage_dir),
            "db_path": str(storage_dir / "chatbot.db"),
            "faiss_dir": str(storage_dir / "faiss"),
            "data_dir": str(sample_data_dir),
            "seed_on_startup": True,
            "enable_messenger": False,
            "verify_token": "test-verify-token",
            "messenger_sync_drain_in_test": True,
            "enable_google_sheet": False,
            "order_sync_dispatch_in_test": True,
            "google_credentials_json": "",
        }
        defaults.update(overrides)
        return Settings(**defaults)

    return _make


@pytest.fixture
def client(make_settings, fake_embeddings, fake_llm):
    settings = make_settings()
    app = create_app(settings=settings, embeddings=fake_embeddings, llm=fake_llm)
    with TestClient(app) as test_client:
        yield test_client
