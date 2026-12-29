"""Embedding provider interface and local HuggingFace adapter."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

from app.services.providers.base import ProviderCapabilities


@dataclass(frozen=True)
class EmbeddingCapabilities(ProviderCapabilities):
    """Capabilities & vector metadata contract for an embedding provider."""

    provider_name: str = "huggingface_local"
    model_name: str = ""
    dimension: int | None = None
    normalize_embeddings: bool = True
    query_prefix: str = ""
    document_prefix: str = ""


class EmbeddingProvider(ABC):
    """Abstract interface for document/query embeddings."""

    @property
    @abstractmethod
    def capabilities(self) -> EmbeddingCapabilities:
        """Return explicit embedding model capabilities and vector contract."""

    @abstractmethod
    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        """Embed a batch of document passages."""

    @abstractmethod
    def embed_query(self, text: str) -> list[float]:
        """Embed a single search query."""

    @abstractmethod
    def as_langchain_embeddings(self) -> Any:
        """Return a LangChain Embeddings-compatible wrapper for FAISS integration."""


class HuggingFaceEmbeddingProvider(EmbeddingProvider):
    """Local HuggingFace sentence-transformers embedding adapter."""

    def __init__(
        self,
        *,
        model_name: str,
        dimension: int | None = None,
        normalize_embeddings: bool = True,
        embeddings: Any = None,
    ) -> None:
        is_e5 = "e5" in model_name.lower()
        inferred_dim = dimension
        if inferred_dim is None and embeddings is None and (
            "minilm" in model_name.lower() or "e5-small" in model_name.lower()
        ):
            inferred_dim = 384
        self._caps = EmbeddingCapabilities(
            provider_name="huggingface_local",
            model_name=model_name,
            dimension=inferred_dim,
            normalize_embeddings=normalize_embeddings,
            query_prefix="query: " if is_e5 else "",
            document_prefix="passage: " if is_e5 else "",
            is_paid=False,
            requires_network=False,
            notes="Local CPU/GPU model; first download requires Internet & disk space.",
        )
        self._embeddings = embeddings

    @property
    def capabilities(self) -> EmbeddingCapabilities:
        return self._caps

    def as_langchain_embeddings(self) -> Any:
        if self._embeddings is None:
            from app.services.embeddings import _E5PrefixEmbeddings

            try:
                from langchain_huggingface import HuggingFaceEmbeddings
            except ImportError as exc:
                raise ImportError(
                    "Local HuggingFace embeddings require 'langchain-huggingface' and "
                    "'sentence-transformers' (which are omitted in the lightweight VPS setup). "
                    "Set EMBEDDING_PROVIDER to 'gemini', 'openai_compatible', 'huggingface', or 'none'."
                ) from exc

            base = HuggingFaceEmbeddings(
                model_name=self._caps.model_name,
                model_kwargs={"device": "cpu"},
                encode_kwargs={"normalize_embeddings": self._caps.normalize_embeddings},
            )
            self._embeddings = (
                _E5PrefixEmbeddings(base) if self._caps.query_prefix else base
            )
        return self._embeddings

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return self.as_langchain_embeddings().embed_documents(texts)

    def embed_query(self, text: str) -> list[float]:
        return self.as_langchain_embeddings().embed_query(text)
