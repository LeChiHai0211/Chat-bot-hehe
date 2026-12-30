"""Per-team pure-Python cosine vector store, BM25 lexical index, and RRF hybrid retrieval."""

from __future__ import annotations

import array
import gc
import hashlib
import json
import logging
import math
import os
import re
import shutil
import tempfile
import threading
import time
import unicodedata
import uuid
from collections import Counter, OrderedDict, defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from difflib import get_close_matches
from pathlib import Path
from typing import TYPE_CHECKING, Any

from langchain_core.documents import Document
from langchain_core.embeddings import Embeddings

from app.db import Database
from app.services.embeddings import (
    GeminiEmbeddings,
    HuggingFaceInferenceEmbeddings,
    OpenAICompatibleEmbeddings,
    _E5PrefixEmbeddings,
)

if TYPE_CHECKING:
    from app.services.providers.embedding import EmbeddingProvider

logger = logging.getLogger(__name__)

VECTOR_INDEX_FILENAME = "index.json"
EMBEDDING_CACHE_FILENAME = "embedding_cache.json"
_MAX_EMBEDDING_CACHE_ENTRIES = 2000
_LEGACY_INDEX_FILENAMES = ("index.faiss", "index.pkl")


def _chunk_cache_key(embedding_model: str, text: str) -> str:
    """Return deterministic SHA-256 cache key scoped to embedding model and chunk text."""
    digest = hashlib.sha256(f"{embedding_model}\0{text}".encode("utf-8")).hexdigest()
    return digest


def strip_vietnamese_accents(text: str) -> str:
    """Convert Vietnamese text to accent-stripped lowercase/preserved form."""
    replaced = text.replace("đ", "d").replace("Đ", "D")
    normalized = unicodedata.normalize("NFD", replaced)
    return "".join(ch for ch in normalized if unicodedata.category(ch) != "Mn")


def _l2_normalize(vector: Sequence[float]) -> array.array:
    """Return a unit-L2-normalized float32 ``array('f')`` copy of ``vector`` (or zeros if norm is 0)."""
    floats = array.array("f", (float(v) for v in vector))
    norm = math.sqrt(sum(v * v for v in floats))
    if norm <= 0.0:
        return array.array("f", [0.0] * len(floats))
    return array.array("f", (v / norm for v in floats))


def _dot(vec_a: Sequence[float], vec_b: Sequence[float]) -> float:
    """Compute dot product between two equally-sized float vectors."""
    if len(vec_a) != len(vec_b):
        return 0.0
    return float(sum(a * b for a, b in zip(vec_a, vec_b)))


class _SimpleVectorStore:
    """Lightweight pure-Python persistent cosine-similarity vector store."""

    FORMAT_VERSION = 1

    def __init__(
        self,
        documents: list[Document],
        vectors: Sequence[Sequence[float]],
        embedding_model: str = "",
        *,
        _pre_normalized: bool = False,
    ) -> None:
        if len(documents) != len(vectors):
            raise ValueError("documents and vectors must have the same length")
        self.documents = documents
        if _pre_normalized:
            self.vectors: list[array.array] = [
                vec
                if isinstance(vec, array.array) and vec.typecode == "f"
                else array.array("f", (float(v) for v in vec))
                for vec in vectors
            ]
        else:
            self.vectors = [_l2_normalize(vec) for vec in vectors]
        self.embedding_model = embedding_model

    @property
    def dimension(self) -> int:
        return len(self.vectors[0]) if self.vectors else 0

    @classmethod
    def from_documents(
        cls,
        documents: list[Document],
        embeddings: Embeddings,
        embedding_model: str = "",
    ) -> _SimpleVectorStore:
        texts = [doc.page_content for doc in documents]
        raw_vectors = embeddings.embed_documents(texts)
        if len(raw_vectors) != len(documents):
            raise ValueError(
                f"Embedding count mismatch: expected {len(documents)}, got {len(raw_vectors)}"
            )
        return cls(
            documents=documents,
            vectors=raw_vectors,
            embedding_model=embedding_model,
        )

    def similarity_search_with_score(
        self,
        query_vector: Sequence[float],
        k: int = 8,
    ) -> list[tuple[Document, float]]:
        """Return top-``k`` ``(Document, cosine_similarity)`` pairs sorted descending."""
        if not self.documents or k <= 0:
            return []
        q_norm = _l2_normalize(query_vector)
        if not any(q_norm):
            return []
        scored = [
            (doc, _dot(q_norm, vec))
            for doc, vec in zip(self.documents, self.vectors)
        ]
        scored.sort(key=lambda pair: pair[1], reverse=True)
        return scored[:k]

    def save(self, index_path: Path) -> None:
        """Atomically persist documents and normalized vectors to ``index_path``."""
        index_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": self.FORMAT_VERSION,
            "embedding_model": self.embedding_model,
            "items": [
                {
                    "page_content": doc.page_content,
                    "metadata": dict(doc.metadata or {}),
                    "vector": vec.tolist() if isinstance(vec, array.array) else list(vec),
                }
                for doc, vec in zip(self.documents, self.vectors)
            ],
        }
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=index_path.parent,
                prefix=".index.",
                suffix=".tmp",
                delete=False,
            ) as tmp_file:
                json.dump(payload, tmp_file, ensure_ascii=False)
                del payload
                tmp_file.flush()
                tmp_path = Path(tmp_file.name)
            os.replace(tmp_path, index_path)
            tmp_path = None
        finally:
            if tmp_path is not None and tmp_path.exists():
                tmp_path.unlink(missing_ok=True)

    @classmethod
    def load(cls, index_path: Path) -> _SimpleVectorStore:
        """Load persisted documents and vectors from ``index_path`` with bounded memory."""
        with index_path.open("r", encoding="utf-8") as fh:
            raw = json.load(fh)
        if not isinstance(raw, dict) or not isinstance(raw.get("items"), list):
            raise ValueError(f"Invalid vector index format in {index_path}")
        embedding_model = str(raw.get("embedding_model", ""))
        items = raw.pop("items")
        del raw
        documents: list[Document] = []
        vectors: list[array.array] = []
        for entry in items:
            if not isinstance(entry, dict):
                raise ValueError(f"Invalid vector index item in {index_path}")
            page_content = str(entry.get("page_content", ""))
            metadata = entry.get("metadata") or {}
            vector = entry.get("vector")
            if not isinstance(metadata, dict) or not isinstance(vector, list):
                raise ValueError(f"Invalid vector index entry fields in {index_path}")
            documents.append(Document(page_content=page_content, metadata=dict(metadata)))
            vectors.append(array.array("f", (float(v) for v in vector)))
        return cls(
            documents=documents,
            vectors=vectors,
            embedding_model=embedding_model,
            _pre_normalized=True,
        )


@dataclass
class _BM25Corpus:
    """In-memory Okapi BM25 index for a team's chunks."""

    docs: list[Document]
    doc_tf: list[Counter[str]]
    doc_ascii_tf: list[Counter[str]]
    doc_lens: list[int]
    doc_ascii_lens: list[int]
    avgdl: float
    avgdl_ascii: float
    df: Counter[str]
    df_ascii: Counter[str]
    title_tokens: list[set[str]]
    title_ascii_tokens: list[set[str]]
    bigrams: list[set[tuple[str, str]]]
    ascii_bigrams: list[set[tuple[str, str]]]


class RAGService:
    """Manages per-team pure-Python cosine vector + BM25 indexes backed by SQLite knowledge items."""

    _PHONETIC_PREFIXES = {
        "tr": ("ch",),
        "ch": ("tr",),
        "s": ("x",),
        "x": ("s",),
        "l": ("n",),
        "n": ("l",),
        "d": ("r", "gi"),
        "r": ("d", "gi"),
        "gi": ("d", "r"),
    }
    _LEXICAL_STOPWORDS = {
        "anh", "chị", "em", "ạ", "có", "bán", "cho", "hỏi", "muốn", "tư", "vấn",
        "sản", "phẩm", "này", "coi", "xem", "giúp", "mình", "công", "ty", "là",
        "của", "với", "về", "một", "những", "các", "nào", "nhé", "khách", "hàng",
        "shop", "ad", "admin", "ơi", "nha", "nhỉ", "nhi", "alo", "hello", "helo",
        "hi", "chào", "xin", "bạn", "vậy", "thế", "dạ", "vâng", "ok", "cảm", "ơn",
        "và", "thì", "bên", "hơn", "so", "hay", "khi", "cũng", "đã", "đang",
        "sẽ", "nhưng", "nếu", "vì", "từ", "lại", "còn", "chỉ", "rất", "mà", "nên",
        "đến", "tại", "được",
    }
    _LEXICAL_STOPWORDS_ASCII = {
        strip_vietnamese_accents(word) for word in _LEXICAL_STOPWORDS
    }
    _VI_SYNONYMS: dict[str, tuple[str, ...]] = {
        "bao nhieu": ("gia", "gia ban", "don gia"),
        "nhieu tien": ("gia", "gia ban", "don gia"),
        "re hon": ("gia", "gia ban", "don gia", "bang gia"),
        "gia re": ("gia", "gia ban", "don gia", "bang gia"),
        "dat hon": ("gia", "gia ban", "don gia", "bang gia"),
        "mac hon": ("gia", "gia ban", "don gia", "bang gia"),
        "ship": ("giao hang", "van chuyen"),
        "phi ship": ("phi giao hang", "phi van chuyen"),
        "freeship": ("free ship", "mien phi van chuyen", "mien phi giao hang"),
        "free ship": ("freeship", "mien phi van chuyen", "mien phi giao hang"),
        "mien phi van chuyen": ("freeship", "mien phi giao hang"),
        "tac dung": ("cong dung", "loi ich"),
        "cong dung": ("tac dung", "loi ich"),
        "yen chung": ("yen hu", "yen chung san"),
    }

    def __init__(
        self,
        db: Database,
        faiss_dir: str,
        embedding_model: str = "",
        embeddings: Embeddings | None = None,
        *,
        embedding_provider: EmbeddingProvider | None = None,
        embeddings_factory: Callable[[], Embeddings | None] | None = None,
        rag_cache_enabled: bool = True,
        rag_cache_ttl: int = 600,
        rag_cache_maxsize: int = 512,
        max_chunks_per_doc: int = 2,
    ) -> None:
        self.db = db
        self.faiss_dir = Path(faiss_dir)
        self.embedding_model = embedding_model
        self._embeddings: Embeddings | None = embeddings
        self._embedding_provider = embedding_provider
        self._embeddings_factory = embeddings_factory
        self._embeddings_resolved: bool = embeddings is not None
        self._rag_cache_enabled = rag_cache_enabled
        self._rag_cache_ttl = max(0, int(rag_cache_ttl))
        self._rag_cache_maxsize = max(1, int(rag_cache_maxsize))
        self._max_chunks_per_doc = max(1, int(max_chunks_per_doc))
        self._embed_lock = threading.Lock()
        self._locks_guard = threading.Lock()
        self._team_locks: dict[str, threading.Lock] = defaultdict(threading.Lock)
        self._indexes: dict[str, _SimpleVectorStore] = {}
        self._loaded_index_meta: dict[str, dict[str, Any]] = {}
        self._team_vocabulary: dict[str, set[str]] = {}
        self._team_ascii_vocabulary: dict[str, set[str]] = {}
        self._team_chunks: dict[str, list[Document]] = {}
        self._team_bm25: dict[str, _BM25Corpus] = {}
        self._team_bm25_version: dict[str, int] = {}
        self._rag_cache: OrderedDict[tuple[Any, ...], tuple[float, list[Document]]] = OrderedDict()
        self._rag_cache_lock = threading.Lock()
        self._splitter_instance: Any = None
        self._faq_splitter_instance: Any = None

    @property
    def _splitter(self) -> Any:
        if self._splitter_instance is None:
            from langchain_text_splitters import RecursiveCharacterTextSplitter

            self._splitter_instance = RecursiveCharacterTextSplitter(
                chunk_size=1000,
                chunk_overlap=150,
                separators=["\n\n", "\n", ". ", " ", ""],
            )
        return self._splitter_instance

    @_splitter.setter
    def _splitter(self, value: Any) -> None:
        self._splitter_instance = value

    @property
    def _faq_splitter(self) -> Any:
        if self._faq_splitter_instance is None:
            from langchain_text_splitters import RecursiveCharacterTextSplitter

            self._faq_splitter_instance = RecursiveCharacterTextSplitter(
                chunk_size=1200,
                chunk_overlap=150,
                separators=["\n\n", "\n", ". ", " ", ""],
            )
        return self._faq_splitter_instance

    @_faq_splitter.setter
    def _faq_splitter(self, value: Any) -> None:
        self._faq_splitter_instance = value

    def _get_team_lock(self, team_id: str) -> threading.Lock:
        with self._locks_guard:
            return self._team_locks[team_id]

    def _get_embeddings(self) -> Embeddings | None:
        if self._embeddings is not None:
            return self._embeddings
        if self._embeddings_resolved:
            return None
        with self._embed_lock:
            if self._embeddings is None and not self._embeddings_resolved:
                if self._embedding_provider is not None:
                    try:
                        self._embeddings = self._embedding_provider.as_langchain_embeddings()
                    except Exception as exc:
                        logger.warning(
                            "Failed to initialize embedding provider (%s); falling back to BM25-only mode.",
                            exc,
                        )
                        self._embeddings = None
                elif self._embeddings_factory is not None:
                    try:
                        self._embeddings = self._embeddings_factory()
                    except Exception as exc:
                        logger.warning(
                            "Failed to initialize embeddings provider (%s); falling back to BM25-only mode.",
                            exc,
                        )
                        self._embeddings = None
                self._embeddings_resolved = True
            return self._embeddings

    def _embedding_metadata(self) -> dict[str, Any]:
        if self._embedding_provider is not None:
            caps = self._embedding_provider.capabilities
            return {
                "provider": caps.provider_name,
                "model": caps.model_name,
                "dimension": caps.dimension,
                "normalize_embeddings": caps.normalize_embeddings,
            }
        emb = self._embeddings
        if isinstance(emb, _E5PrefixEmbeddings):
            emb = emb._inner
        if isinstance(emb, GeminiEmbeddings):
            provider = "gemini"
        elif isinstance(emb, OpenAICompatibleEmbeddings):
            provider = "openai_compatible"
        elif isinstance(emb, HuggingFaceInferenceEmbeddings):
            provider = "huggingface"
        elif emb is not None:
            provider = "custom"
        else:
            provider = "none"
        return {
            "provider": provider,
            "model": self.embedding_model or getattr(emb, "model", ""),
            "dimension": getattr(emb, "output_dimensionality", None),
            "normalize_embeddings": True,
        }

    def _cache_model_key(self) -> str:
        """Return embedding cache scope key incorporating configured dimension when set."""
        dim = self._embedding_metadata().get("dimension")
        if dim is not None:
            return f"{self.embedding_model}:dim={int(dim)}"
        return self.embedding_model

    def _cleanup_orphaned_staging(self, team_dir: Path) -> None:
        if not team_dir.exists():
            return
        for entry in team_dir.iterdir():
            if entry.is_dir() and entry.name.startswith("staging_v"):
                shutil.rmtree(entry, ignore_errors=True)

    @staticmethod
    def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = path.with_name(f"{path.name}.{uuid.uuid4().hex[:8]}.tmp")
        tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(str(tmp_path), str(path))

    @staticmethod
    def _read_json(path: Path) -> dict[str, Any] | None:
        if not path.exists():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except Exception:
            return None

    def _invalidate_team_rag_cache(self, team_id: str) -> None:
        with self._rag_cache_lock:
            keys_to_drop = [k for k in self._rag_cache if k[0] == team_id]
            for k in keys_to_drop:
                self._rag_cache.pop(k, None)
        self._team_bm25_version.pop(team_id, None)

    def _prune_old_versions(self, team_dir: Path, keep_versions: set[int]) -> None:
        if not team_dir.exists():
            return
        for entry in team_dir.iterdir():
            if not entry.is_dir():
                continue
            match = re.fullmatch(r"index_v(\d+)", entry.name)
            if not match:
                continue
            ver = int(match.group(1))
            if ver not in keep_versions:
                shutil.rmtree(entry, ignore_errors=True)

    def _load_versioned_index(
        self,
        team_id: str,
        team_dir: Path,
    ) -> tuple[_SimpleVectorStore, dict[str, Any]] | None:
        current_path = team_dir / "current.json"
        pointer = self._read_json(current_path)
        if pointer is None:
            # Backward-compatible read of legacy unversioned index if present.
            legacy_index_path = team_dir / VECTOR_INDEX_FILENAME
            if legacy_index_path.exists():
                try:
                    vs = _SimpleVectorStore.load(legacy_index_path)
                    return vs, {"index_version": 0, "knowledge_version": 0, "legacy": True}
                except Exception as exc:
                    logger.warning(
                        "Failed loading legacy vector index %s for team=%s: %s",
                        legacy_index_path,
                        team_id,
                        exc,
                    )
            return None

        if pointer.get("empty") is True:
            return None

        candidates: list[int] = []
        if isinstance(pointer.get("active_version"), int):
            candidates.append(pointer["active_version"])
        if isinstance(pointer.get("previous_version"), int):
            candidates.append(pointer["previous_version"])

        for ver in candidates:
            ver_dir = team_dir / f"index_v{ver}"
            index_path = ver_dir / VECTOR_INDEX_FILENAME
            if not index_path.exists():
                continue
            meta = self._read_json(ver_dir / "meta.json") or {}
            try:
                vs = _SimpleVectorStore.load(index_path)
                if ver != pointer.get("active_version"):
                    logger.warning(
                        "Recovered team=%s vector index by falling back from v%s to v%s",
                        team_id,
                        pointer.get("active_version"),
                        ver,
                    )
                    self._atomic_write_json(
                        current_path,
                        {
                            "active_version": ver,
                            "previous_version": None,
                            "knowledge_version": meta.get("knowledge_version", 1),
                            "updated_at": datetime.now(timezone.utc).isoformat(),
                        },
                    )
                    self.db.set_active_index_version(team_id, ver)
                return vs, meta
            except Exception as exc:
                logger.warning("Failed loading vector index %s for team=%s: %s", index_path, team_id, exc)
                continue
        return None

    def warmup(self, team_id: str | None = None) -> None:
        """Preload BM25 corpus, vocabularies, and any persisted index.json without remote API calls."""
        self._get_embeddings()
        if not team_id:
            return
        lock = self._get_team_lock(team_id)
        with lock:
            team_dir = self._team_index_dir(team_id)
            self._cleanup_orphaned_staging(team_dir)
            if team_id not in self._indexes:
                loaded = self._load_versioned_index(team_id, team_dir)
                if loaded is not None:
                    self._indexes[team_id], self._loaded_index_meta[team_id] = loaded
            self._get_team_vocabularies(team_id)
            self._get_bm25_corpus(team_id)

    def _team_index_dir(self, team_id: str) -> Path:
        safe_team = re.sub(r"[^A-Za-z0-9._-]", "_", team_id.strip()) or "default"
        return self.faiss_dir / safe_team

    @staticmethod
    def _cleanup_legacy_index_files(index_dir: Path) -> None:
        for filename in _LEGACY_INDEX_FILENAMES:
            stale_path = index_dir / filename
            if stale_path.exists():
                stale_path.unlink(missing_ok=True)

    @staticmethod
    def _ordered_tokens(text: str) -> list[str]:
        return re.findall(r"[^\W_]+", text.lower(), flags=re.UNICODE)

    @classmethod
    def _ordered_ascii_tokens(cls, text: str) -> list[str]:
        return re.findall(r"[^\W_]+", strip_vietnamese_accents(text.lower()), flags=re.UNICODE)

    @classmethod
    def _tokens(cls, text: str) -> set[str]:
        return set(cls._ordered_tokens(text))

    @classmethod
    def _filter_bm25_tokens(cls, tokens: list[str], stopwords: set[str]) -> list[str]:
        filtered = [tok for tok in tokens if len(tok) >= 2 and tok not in stopwords]
        return filtered if filtered else [tok for tok in tokens if tok not in stopwords]

    def _split_item_to_chunks(self, item: dict[str, Any], team_id: str) -> list[Document]:
        """Split a knowledge item into structure-aware chunks shared by vector and BM25 search."""
        title = str(item.get("title", "")).strip()
        content = str(item.get("content", "")).strip()
        item_type = str(item.get("item_type", "document")).strip() or "document"
        if not title and not content:
            return []

        metadata = {
            "id": item["id"],
            "title": title,
            "item_type": item_type,
            "team_id": team_id,
        }

        if item_type == "faq":
            sections = (
                [sec.strip() for sec in content.split("\n\n---\n\n") if sec.strip()]
                if "\n\n---\n\n" in content
                else [content]
            )
            faq_docs: list[Document] = []
            for sec in sections:
                sec_text = (
                    sec
                    if not title or sec.lower().startswith(title.lower())
                    else f"{title}\n\n{sec}"
                )
                if len(sec_text) <= 1800:
                    faq_docs.append(Document(page_content=sec_text, metadata=dict(metadata)))
                else:
                    split_docs = self._faq_splitter.split_documents(
                        [Document(page_content=sec_text, metadata=dict(metadata))]
                    )
                    for idx, chunk in enumerate(split_docs):
                        chunk_text = chunk.page_content.strip()
                        if idx > 0 and title and not chunk_text.startswith(f"[{title}]") and not chunk_text.startswith(title):
                            chunk_text = f"[{title}]\n{chunk_text}"
                        faq_docs.append(Document(page_content=chunk_text, metadata=dict(metadata)))
            return faq_docs

        if title and content:
            title_norm = strip_vietnamese_accents(title).lower().strip()
            content_norm = strip_vietnamese_accents(content).lower().strip()
            if content_norm.startswith(title_norm):
                raw_text = content
            else:
                # Strip duplicated suffix/prefix overlap (>= 3 words) between title and content
                title_words = title.split()
                content_words = content.split()
                overlap = 0
                max_ov = min(len(title_words), len(content_words), 14)
                for n in range(max_ov, 2, -1):
                    t_tail = [strip_vietnamese_accents(w).lower().strip(".,:;()[]{}") for w in title_words[-n:]]
                    c_head = [strip_vietnamese_accents(w).lower().strip(".,:;()[]{}") for w in content_words[:n]]
                    if t_tail == c_head and any(t_tail):
                        overlap = n
                        break
                if overlap:
                    trimmed_content = " ".join(content_words[overlap:]).lstrip(" -:,.")
                    raw_text = f"{title}\n\n{trimmed_content}" if trimmed_content else title
                else:
                    raw_text = f"{title}\n\n{content}"
        else:
            raw_text = title or content
        split_docs = self._splitter.split_documents(
            [Document(page_content=raw_text, metadata=dict(metadata))]
        )
        result_docs: list[Document] = []
        for idx, chunk in enumerate(split_docs):
            chunk_text = chunk.page_content.strip()
            if idx > 0 and title and not chunk_text.startswith(f"[{title}]") and not chunk_text.startswith(title):
                chunk_text = f"[{title}]\n{chunk_text}"
            chunk_meta = dict(metadata)
            conflict_types = self._detect_chunk_conflicts(chunk_text)
            if conflict_types:
                chunk_meta["has_source_conflict"] = True
                chunk_meta["conflict_types"] = conflict_types
            result_docs.append(Document(page_content=chunk_text, metadata=chunk_meta))
        return result_docs

    @staticmethod
    def _detect_chunk_conflicts(text: str) -> list[str]:
        """Tag chunks carrying known multi-source conflicts for non-destructive guardrail repair."""
        ascii_low = strip_vietnamese_accents(text or "").lower()
        tags: list[str] = []
        if (
            ("56766666678" in ascii_low or "114808088888" in ascii_low)
            or ("co phan dt food" in ascii_low and "tnhh dt food" in ascii_low)
        ):
            tags.append("legal_entity_bank")
        has_3_5 = bool(re.search(r"\b3\s*[\-–—]\s*5\s*ngay\b", ascii_low))
        has_7 = bool(re.search(r"\b0?7\s*ngay\b", ascii_low))
        if has_3_5 and has_7 and ("hoan tien" in ascii_low or "hoan tra" in ascii_low or "doi tra" in ascii_low):
            tags.append("refund_timeline")
        if "dt-ys70" in ascii_low or "dt-yt800" in ascii_low:
            tags.append("pending_sku")
        return tags

    def _build_chunks_for_items(
        self,
        items: list[dict[str, Any]],
        team_id: str,
    ) -> list[Document]:
        chunks: list[Document] = []
        for item in items:
            chunks.extend(self._split_item_to_chunks(item, team_id))
        return chunks

    def _build_bm25_corpus(self, chunks: list[Document]) -> _BM25Corpus:
        doc_tf: list[Counter[str]] = []
        doc_ascii_tf: list[Counter[str]] = []
        doc_lens: list[int] = []
        doc_ascii_lens: list[int] = []
        df: Counter[str] = Counter()
        df_ascii: Counter[str] = Counter()
        title_tokens_list: list[set[str]] = []
        title_ascii_tokens_list: list[set[str]] = []
        bigrams_list: list[set[tuple[str, str]]] = []
        ascii_bigrams_list: list[set[tuple[str, str]]] = []

        for doc in chunks:
            tokens = self._filter_bm25_tokens(
                self._ordered_tokens(doc.page_content),
                self._LEXICAL_STOPWORDS,
            )
            ascii_tokens = self._filter_bm25_tokens(
                self._ordered_ascii_tokens(doc.page_content),
                self._LEXICAL_STOPWORDS_ASCII,
            )
            tf = Counter(tokens)
            ascii_tf = Counter(ascii_tokens)
            doc_tf.append(tf)
            doc_ascii_tf.append(ascii_tf)
            doc_lens.append(len(tokens))
            doc_ascii_lens.append(len(ascii_tokens))
            df.update(tf.keys())
            df_ascii.update(ascii_tf.keys())

            title_str = str((doc.metadata or {}).get("title", ""))
            title_tokens_list.append(
                set(self._filter_bm25_tokens(self._ordered_tokens(title_str), self._LEXICAL_STOPWORDS))
            )
            title_ascii_tokens_list.append(
                set(self._filter_bm25_tokens(self._ordered_ascii_tokens(title_str), self._LEXICAL_STOPWORDS_ASCII))
            )
            bigrams_list.append(
                {(tokens[i], tokens[i + 1]) for i in range(len(tokens) - 1)}
            )
            ascii_bigrams_list.append(
                {(ascii_tokens[i], ascii_tokens[i + 1]) for i in range(len(ascii_tokens) - 1)}
            )

        num_docs = len(chunks)
        avgdl = (sum(doc_lens) / num_docs) if num_docs else 1.0
        avgdl_ascii = (sum(doc_ascii_lens) / num_docs) if num_docs else 1.0

        return _BM25Corpus(
            docs=chunks,
            doc_tf=doc_tf,
            doc_ascii_tf=doc_ascii_tf,
            doc_lens=doc_lens,
            doc_ascii_lens=doc_ascii_lens,
            avgdl=avgdl or 1.0,
            avgdl_ascii=avgdl_ascii or 1.0,
            df=df,
            df_ascii=df_ascii,
            title_tokens=title_tokens_list,
            title_ascii_tokens=title_ascii_tokens_list,
            bigrams=bigrams_list,
            ascii_bigrams=ascii_bigrams_list,
        )

    def _populate_vocabularies(
        self,
        team_id: str,
        items: list[dict[str, Any]],
    ) -> tuple[set[str], set[str]]:
        vocabulary: set[str] = set()
        ascii_vocabulary: set[str] = set()
        for item in items:
            combined = f"{item['title']}\n{item['content']}"
            vocabulary.update(self._ordered_tokens(combined))
            ascii_vocabulary.update(self._ordered_ascii_tokens(combined))
        self._team_vocabulary[team_id] = vocabulary
        self._team_ascii_vocabulary[team_id] = ascii_vocabulary
        return vocabulary, ascii_vocabulary

    def _get_team_vocabularies(self, team_id: str) -> tuple[set[str], set[str]]:
        vocabulary = self._team_vocabulary.get(team_id)
        ascii_vocabulary = self._team_ascii_vocabulary.get(team_id)
        if vocabulary is None or ascii_vocabulary is None:
            items = self.db.get_active_indexable_items(team_id)
            return self._populate_vocabularies(team_id, items)
        return vocabulary, ascii_vocabulary

    def _refresh_bm25_if_stale_unlocked(self, team_id: str, knowledge_version: int) -> None:
        """Ensure in-memory BM25 corpus and vocabularies stay synced with SQLite knowledge_version."""
        if (
            self._team_bm25_version.get(team_id) == knowledge_version
            and team_id in self._team_bm25
            and team_id in self._team_vocabulary
            and team_id in self._team_ascii_vocabulary
        ):
            return
        items = self.db.get_active_indexable_items(team_id)
        if not items:
            self._team_vocabulary[team_id] = set()
            self._team_ascii_vocabulary[team_id] = set()
            self._team_chunks[team_id] = []
            self._team_bm25[team_id] = self._build_bm25_corpus([])
            self._team_bm25_version[team_id] = knowledge_version
            return
        self._populate_vocabularies(team_id, items)
        chunks = self._build_chunks_for_items(items, team_id)
        self._team_chunks[team_id] = chunks
        self._team_bm25[team_id] = self._build_bm25_corpus(chunks)
        self._team_bm25_version[team_id] = knowledge_version

    def _get_team_chunks(self, team_id: str) -> list[Document]:
        chunks = self._team_chunks.get(team_id)
        if chunks is None:
            team_state = self.db.get_team_state(team_id)
            kv = int(team_state["knowledge_version"])
            self._refresh_bm25_if_stale_unlocked(team_id, kv)
            chunks = self._team_chunks.get(team_id, [])
        return chunks

    def _get_bm25_corpus(self, team_id: str) -> _BM25Corpus:
        corpus = self._team_bm25.get(team_id)
        if corpus is None:
            chunks = self._get_team_chunks(team_id)
            corpus = self._team_bm25.get(team_id) or self._build_bm25_corpus(chunks)
            self._team_bm25[team_id] = corpus
        return corpus

    def _bm25_search(self, team_id: str, query: str, k: int) -> list[Document]:
        corpus = self._get_bm25_corpus(team_id)
        if not corpus.docs or k <= 0:
            return []

        q_tokens = self._filter_bm25_tokens(
            self._ordered_tokens(query),
            self._LEXICAL_STOPWORDS,
        )
        q_ascii_tokens = self._filter_bm25_tokens(
            self._ordered_ascii_tokens(query),
            self._LEXICAL_STOPWORDS_ASCII,
        )
        if not q_tokens and not q_ascii_tokens:
            return []

        q_token_set = set(q_tokens)
        q_ascii_set = set(q_ascii_tokens)
        q_bigrams = {(q_tokens[i], q_tokens[i + 1]) for i in range(len(q_tokens) - 1)}
        q_ascii_bigrams = {
            (q_ascii_tokens[i], q_ascii_tokens[i + 1])
            for i in range(len(q_ascii_tokens) - 1)
        }

        num_docs = len(corpus.docs)
        k1 = 1.5
        b = 0.75
        scored: list[tuple[float, Document]] = []

        for idx, doc in enumerate(corpus.docs):
            tf_map = corpus.doc_tf[idx]
            ascii_tf_map = corpus.doc_ascii_tf[idx]

            bm25_accented = 0.0
            dl = corpus.doc_lens[idx] or 1
            for term in q_token_set:
                tf = tf_map.get(term, 0)
                if tf <= 0:
                    continue
                df = corpus.df.get(term, 0)
                idf = math.log(1.0 + (num_docs - df + 0.5) / (df + 0.5))
                denom = tf + k1 * (1.0 - b + b * dl / corpus.avgdl)
                bm25_accented += idf * ((tf * (k1 + 1.0)) / denom)

            bm25_ascii = 0.0
            dl_ascii = corpus.doc_ascii_lens[idx] or 1
            for term in q_ascii_set:
                tf = ascii_tf_map.get(term, 0)
                if tf <= 0:
                    continue
                df = corpus.df_ascii.get(term, 0)
                idf = math.log(1.0 + (num_docs - df + 0.5) / (df + 0.5))
                denom = tf + k1 * (1.0 - b + b * dl_ascii / corpus.avgdl_ascii)
                bm25_ascii += idf * ((tf * (k1 + 1.0)) / denom)

            if bm25_accented <= 0.0 and bm25_ascii <= 0.0:
                continue

            title_overlap = len(q_token_set & corpus.title_tokens[idx])
            title_ascii_overlap = len(q_ascii_set & corpus.title_ascii_tokens[idx])
            bigram_overlap = len(q_bigrams & corpus.bigrams[idx])
            ascii_bigram_overlap = len(q_ascii_bigrams & corpus.ascii_bigrams[idx])

            score = (
                bm25_accented
                + 0.7 * bm25_ascii
                + 0.5 * max(title_overlap, title_ascii_overlap)
                + 0.35 * max(bigram_overlap, ascii_bigram_overlap)
            )
            scored.append((score, doc))

        scored.sort(key=lambda item: item[0], reverse=True)
        return [doc for _, doc in scored[:k]]

    def _correct_query(self, team_id: str, query: str) -> tuple[str, list[tuple[str, str]]]:
        vocabulary, ascii_vocabulary = self._get_team_vocabularies(team_id)
        corrections: list[tuple[str, str]] = []
        corrected_tokens: list[str] = []

        for token in re.findall(r"[^\W_]+|[^\w\s]", query.lower(), flags=re.UNICODE):
            if not token.isalnum() or len(token) < 3:
                corrected_tokens.append(token)
                continue

            ascii_token = strip_vietnamese_accents(token)
            if token in vocabulary or ascii_token in ascii_vocabulary:
                corrected_tokens.append(token)
                continue

            phonetic_matches = [
                prefix + token[len(source_prefix):]
                for source_prefix, prefixes in RAGService._PHONETIC_PREFIXES.items()
                if token.startswith(source_prefix)
                for prefix in prefixes
                if prefix + token[len(source_prefix):] in vocabulary
            ]
            matches = phonetic_matches
            if not matches and len(token) >= 4:
                matches = get_close_matches(
                    token,
                    vocabulary,
                    n=1,
                    cutoff=0.78,
                )

            if matches and abs(len(matches[0]) - len(token)) <= 1:
                corrections.append((token, matches[0]))
                corrected_tokens.append(matches[0])
            else:
                corrected_tokens.append(token)

        return " ".join(corrected_tokens), corrections

    @classmethod
    def _expand_vi_synonyms(cls, text: str) -> str:
        ascii_lower = strip_vietnamese_accents(text.lower())
        extra_terms: list[str] = []
        for phrase, synonyms in cls._VI_SYNONYMS.items():
            if re.search(rf"(?<!\w){re.escape(phrase)}(?!\w)", ascii_lower):
                extra_terms.extend(synonyms)
        if not extra_terms:
            return text
        return f"{text} {' '.join(extra_terms)}"

    @staticmethod
    def _mirror_root_index(team_dir: Path, version_dir: Path) -> None:
        """Atomically mirror ``version_dir / index.json`` to ``team_dir / index.json``."""
        src_f = version_dir / VECTOR_INDEX_FILENAME
        dst_f = team_dir / VECTOR_INDEX_FILENAME
        if not src_f.exists():
            return
        tmp_f = team_dir / f"{VECTOR_INDEX_FILENAME}.{uuid.uuid4().hex[:8]}.tmp"
        try:
            shutil.copy2(src_f, tmp_f)
            os.replace(str(tmp_f), str(dst_f))
        except PermissionError:
            tmp_f.unlink(missing_ok=True)

    def _mark_index_empty(self, team_id: str, team_dir: Path, knowledge_version: int) -> None:
        """Clear in-memory vector index and mark current.json empty if versioned."""
        self._indexes.pop(team_id, None)
        self._loaded_index_meta.pop(team_id, None)
        current_path = team_dir / "current.json"
        if current_path.exists():
            prev_ptr = self._read_json(current_path) or {}
            self._atomic_write_json(
                current_path,
                {
                    "active_version": None,
                    "previous_version": prev_ptr.get("active_version"),
                    "knowledge_version": knowledge_version,
                    "empty": True,
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                },
            )
            (team_dir / VECTOR_INDEX_FILENAME).unlink(missing_ok=True)
            self._cleanup_legacy_index_files(team_dir)
        self.db.set_active_index_version(team_id, 0)

    def _rebuild_team_index_unlocked(self, team_id: str) -> int:
        """Rebuild and persist a versioned vector + BM25 index via staging + atomic switch."""
        items = self.db.get_active_indexable_items(team_id)
        team_dir = self._team_index_dir(team_id)
        team_state = self.db.get_team_state(team_id)
        knowledge_version = int(team_state["knowledge_version"])
        self._invalidate_team_rag_cache(team_id)

        if not items:
            self._team_vocabulary.pop(team_id, None)
            self._team_ascii_vocabulary.pop(team_id, None)
            self._team_chunks.pop(team_id, None)
            self._team_bm25.pop(team_id, None)
            self._team_bm25_version.pop(team_id, None)
            self._mark_index_empty(team_id, team_dir, knowledge_version)
            return 0

        self._populate_vocabularies(team_id, items)
        chunks = self._build_chunks_for_items(items, team_id)
        self._team_chunks[team_id] = chunks
        self._team_bm25[team_id] = self._build_bm25_corpus(chunks)
        self._team_bm25_version[team_id] = knowledge_version

        if not chunks:
            self._mark_index_empty(team_id, team_dir, knowledge_version)
            return 0

        team_dir.mkdir(parents=True, exist_ok=True)
        self._cleanup_orphaned_staging(team_dir)

        embeddings = self._get_embeddings()
        if embeddings is None:
            logger.info(
                "No embeddings configured for team '%s'; keeping BM25-only mode without altering existing vector index.",
                team_id,
            )
            return len(chunks)

        current_path = team_dir / "current.json"
        pointer = self._read_json(current_path) or {}
        prev_ver = pointer.get("active_version")
        if not isinstance(prev_ver, int):
            prev_ver = None

        existing_versions = [
            int(m.group(1))
            for entry in team_dir.iterdir()
            if entry.is_dir() and (m := re.fullmatch(r"index_v(\d+)", entry.name))
        ]
        next_ver = max([prev_ver or 0, int(team_state.get("active_index_version", 0)), *existing_versions, 0]) + 1

        staging_dir = team_dir / f"staging_v{next_ver}_{uuid.uuid4().hex[:8]}"
        target_dir = team_dir / f"index_v{next_ver}"

        try:
            cache_model_key = self._cache_model_key()
            configured_dim_for_cache = self._embedding_metadata().get("dimension")
            cache_path = team_dir / EMBEDDING_CACHE_FILENAME
            raw_cache = self._read_json(cache_path) or {}
            emb_cache: dict[str, list[float]] = (
                raw_cache.get("vectors", {})
                if isinstance(raw_cache, dict) and raw_cache.get("embedding_model") == cache_model_key and isinstance(raw_cache.get("vectors"), dict)
                else {}
            )
            # Bootstrap cache from currently active vector store if its embedding_model and dimension match
            active_vs = self._indexes.get(team_id)
            if active_vs is None:
                root_index_path = team_dir / VECTOR_INDEX_FILENAME
                if root_index_path.exists():
                    try:
                        active_vs = _SimpleVectorStore.load(root_index_path)
                    except Exception:
                        active_vs = None
            if (
                active_vs is not None
                and active_vs.embedding_model == self.embedding_model
                and (
                    configured_dim_for_cache is None
                    or active_vs.dimension == int(configured_dim_for_cache)
                )
                and len(active_vs.documents) == len(active_vs.vectors)
            ):
                for prev_doc, prev_vec in zip(active_vs.documents, active_vs.vectors):
                    ck = _chunk_cache_key(cache_model_key, prev_doc.page_content)
                    if ck not in emb_cache:
                        emb_cache[ck] = prev_vec.tolist() if isinstance(prev_vec, array.array) else list(prev_vec)

            resolved_vectors: list[list[float] | None] = [None] * len(chunks)
            missing_indices: list[int] = []
            missing_texts: list[str] = []
            current_keys: list[str] = []
            for idx, doc in enumerate(chunks):
                ck = _chunk_cache_key(cache_model_key, doc.page_content)
                current_keys.append(ck)
                cached_vec = emb_cache.get(ck)
                if isinstance(cached_vec, list) and cached_vec:
                    resolved_vectors[idx] = cached_vec
                else:
                    missing_indices.append(idx)
                    missing_texts.append(doc.page_content)

            if missing_texts:
                logger.info(
                    "RAG embedding cache for team='%s': %d hit, %d miss (embedding only missing chunks).",
                    team_id,
                    len(chunks) - len(missing_texts),
                    len(missing_texts),
                )
                new_vecs = embeddings.embed_documents(missing_texts)
                if len(new_vecs) != len(missing_indices):
                    raise ValueError(
                        f"Embedding count mismatch: expected {len(missing_indices)}, got {len(new_vecs)}"
                    )
                for idx, vec in zip(missing_indices, new_vecs):
                    norm_list = _l2_normalize(vec).tolist()
                    resolved_vectors[idx] = norm_list
                    emb_cache[current_keys[idx]] = norm_list
            else:
                logger.info(
                    "RAG embedding cache for team='%s': 100%% hit (%d chunks, 0 embedding API calls).",
                    team_id,
                    len(chunks),
                )

            final_vectors: list[list[float]] = [v for v in resolved_vectors if v is not None]
            vectorstore = _SimpleVectorStore(
                documents=chunks,
                vectors=final_vectors,
                embedding_model=self.embedding_model,
            )

            # Persist updated cache (always retain current chunk keys, cap total entries)
            pruned_cache: dict[str, list[float]] = {ck: emb_cache[ck] for ck in current_keys if ck in emb_cache}
            if len(pruned_cache) < _MAX_EMBEDDING_CACHE_ENTRIES:
                for ck, vec in emb_cache.items():
                    if ck not in pruned_cache:
                        pruned_cache[ck] = vec
                        if len(pruned_cache) >= _MAX_EMBEDDING_CACHE_ENTRIES:
                            break
            try:
                self._atomic_write_json(
                    cache_path,
                    {"embedding_model": cache_model_key, "vectors": pruned_cache},
                )
            except Exception as cache_exc:
                logger.warning("Failed persisting embedding cache for team='%s': %s", team_id, cache_exc)

            staging_dir.mkdir(parents=True, exist_ok=True)
            staging_index_path = staging_dir / VECTOR_INDEX_FILENAME
            vectorstore.save(staging_index_path)

            actual_dim = vectorstore.dimension
            actual_count = len(vectorstore.documents)
            if actual_dim <= 0 or actual_count != len(chunks):
                raise RuntimeError(
                    f"Vector index verification failed: dim={actual_dim}, count={actual_count}, expected={len(chunks)}"
                )

            emb_meta = self._embedding_metadata()
            configured_dim = emb_meta.get("dimension")
            if configured_dim is not None and actual_dim != int(configured_dim):
                raise RuntimeError(
                    f"Vector index dimension mismatch: index={actual_dim}, provider={configured_dim}"
                )

            meta_payload = {
                "provider": emb_meta["provider"],
                "model": emb_meta["model"],
                "dimension": actual_dim,
                "normalize_embeddings": bool(emb_meta["normalize_embeddings"]),
                "knowledge_version": knowledge_version,
                "index_version": next_ver,
                "vector_count": actual_count,
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
            self._atomic_write_json(staging_dir / "meta.json", meta_payload)

            # Verify staging index can be loaded cleanly and answers a non-zero probe query before switching.
            verified_vs = _SimpleVectorStore.load(staging_index_path)
            probe_vec = [1.0] + [0.0] * (actual_dim - 1)
            probe_results = verified_vs.similarity_search_with_score(probe_vec, k=1)
            if not probe_results:
                raise RuntimeError("Vector index verification probe query returned no results.")

            os.replace(str(staging_dir), str(target_dir))
            had_unversioned_legacy = (team_dir / VECTOR_INDEX_FILENAME).exists() and not current_path.exists()
            self._atomic_write_json(
                current_path,
                {
                    "active_version": next_ver,
                    "previous_version": prev_ver,
                    "knowledge_version": knowledge_version,
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                },
            )
            if not had_unversioned_legacy:
                self._mirror_root_index(team_dir, target_dir)

            self._indexes[team_id] = verified_vs
            self._loaded_index_meta[team_id] = meta_payload
            self.db.set_active_index_version(team_id, next_ver)

            keep = {next_ver}
            if prev_ver is not None:
                keep.add(prev_ver)
            self._prune_old_versions(team_dir, keep)
            del vectorstore
            gc.collect()
            return len(chunks)
        except Exception:
            shutil.rmtree(staging_dir, ignore_errors=True)
            raise

    def rollback_team_index(self, team_id: str) -> int | None:
        """Roll back ``team_id``'s active vector index to ``previous_version`` if available."""
        lock = self._get_team_lock(team_id)
        with lock:
            team_dir = self._team_index_dir(team_id)
            current_path = team_dir / "current.json"
            pointer = self._read_json(current_path)
            if not pointer:
                return None
            prev_ver = pointer.get("previous_version")
            if not isinstance(prev_ver, int):
                return None

            prev_dir = team_dir / f"index_v{prev_ver}"
            prev_index_path = prev_dir / VECTOR_INDEX_FILENAME
            if not prev_index_path.exists():
                return None

            meta = self._read_json(prev_dir / "meta.json") or {}
            verified_vs = _SimpleVectorStore.load(prev_index_path)
            self._atomic_write_json(
                current_path,
                {
                    "active_version": prev_ver,
                    "previous_version": pointer.get("active_version"),
                    "knowledge_version": meta.get("knowledge_version", 1),
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                },
            )
            self._mirror_root_index(team_dir, prev_dir)
            self._indexes[team_id] = verified_vs
            self._loaded_index_meta[team_id] = meta
            self.db.set_active_index_version(team_id, prev_ver)
            self._invalidate_team_rag_cache(team_id)
            return prev_ver

    def rebuild_team_index(self, team_id: str) -> int:
        """Rebuild and persist the vector + BM25 index for ``team_id`` from active non-prompt items."""
        lock = self._get_team_lock(team_id)
        with lock:
            return self._rebuild_team_index_unlocked(team_id)

    def search(
        self,
        team_id: str,
        query: str,
        k: int = 8,
        *,
        typo_query: str | None = None,
        max_chunks_per_doc: int | None = None,
    ) -> list[Document]:
        """Search a team's BM25 + vector indexes via Reciprocal Rank Fusion (RRF)."""
        if not query or not query.strip() or k <= 0:
            return []

        lock = self._get_team_lock(team_id)
        with lock:
            team_state = self.db.get_team_state(team_id)
            knowledge_version = int(team_state["knowledge_version"])
            # Always keep BM25 + vocabularies fresh even in BM25-only mode (embedding_provider="none").
            self._refresh_bm25_if_stale_unlocked(team_id, knowledge_version)

            vectorstore = self._indexes.get(team_id)
            loaded_meta = self._loaded_index_meta.get(team_id, {})
            embeddings = self._get_embeddings()

            if vectorstore is None and embeddings is not None:
                team_dir = self._team_index_dir(team_id)
                loaded = self._load_versioned_index(team_id, team_dir)
                if loaded is not None:
                    vectorstore, loaded_meta = loaded
                    self._indexes[team_id] = vectorstore
                    self._loaded_index_meta[team_id] = loaded_meta
                else:
                    try:
                        rebuilt = self._rebuild_team_index_unlocked(team_id)
                        if rebuilt <= 0:
                            return []
                        vectorstore = self._indexes.get(team_id)
                        loaded_meta = self._loaded_index_meta.get(team_id, {})
                    except Exception as exc:
                        logger.warning(
                            "Lazy vector index rebuild failed for team '%s' (%s); falling back to BM25 for this search.",
                            team_id,
                            exc,
                        )
                        vectorstore = None
            if (
                embeddings is not None
                and vectorstore is not None
                and not loaded_meta.get("legacy")
                and (
                    int(loaded_meta.get("knowledge_version", 0)) < knowledge_version
                    or (
                        bool(self.embedding_model)
                        and vectorstore.embedding_model != self.embedding_model
                    )
                    or (
                        (configured_dim := self._embedding_metadata().get("dimension")) is not None
                        and vectorstore.dimension != int(configured_dim)
                    )
                )
            ):
                # Avoid serving stale/mismatched versioned index when knowledge_version, model, or dimension changed.
                try:
                    rebuilt = self._rebuild_team_index_unlocked(team_id)
                    if rebuilt <= 0:
                        return []
                    vectorstore = self._indexes.get(team_id)
                    loaded_meta = self._loaded_index_meta.get(team_id, {})
                except Exception as exc:
                    logger.warning(
                        "Stale vector index rebuild failed for team '%s' (%s); keeping active index / BM25 fallback.",
                        team_id,
                        exc,
                    )

            index_version = int(loaded_meta.get("index_version", 0))
            effective_cap = (
                self._max_chunks_per_doc
                if max_chunks_per_doc is None
                else max(1, int(max_chunks_per_doc))
            )
            cache_key = (
                team_id,
                knowledge_version,
                index_version,
                query.strip().lower(),
                (typo_query or "").strip().lower(),
                k,
                effective_cap,
            )
            if self._rag_cache_enabled and self._rag_cache_ttl > 0:
                now_mono = time.monotonic()
                with self._rag_cache_lock:
                    cached = self._rag_cache.get(cache_key)
                    if cached is not None:
                        exp, cached_docs = cached
                        if exp > now_mono:
                            self._rag_cache.move_to_end(cache_key)
                            return [
                                Document(page_content=d.page_content, metadata=dict(d.metadata or {}))
                                for d in cached_docs
                            ]
                        self._rag_cache.pop(cache_key, None)

            if typo_query is not None:
                _, corrections = self._correct_query(team_id, typo_query)
                corrected_query = query
                for original, corrected in corrections:
                    corrected_query = re.sub(
                        rf"(?<!\w){re.escape(original)}(?!\w)",
                        corrected,
                        corrected_query,
                        flags=re.IGNORECASE | re.UNICODE,
                    )
            else:
                corrected_query, corrections = self._correct_query(team_id, query)

            candidate_k = max(k * 3, 12)
            bm25_docs = self._bm25_search(
                team_id,
                self._expand_vi_synonyms(corrected_query),
                candidate_k,
            )
            vocabulary, ascii_vocabulary = self._get_team_vocabularies(team_id)
            vocab_snapshot = set(vocabulary)
            ascii_vocab_snapshot = set(ascii_vocabulary)

        # Perform remote embedding queries & RRF fusion OUTSIDE the per-team lock so concurrent
        # requests for the same team are not serialized across network I/O.
        rrf_k = 60
        fused_scores: dict[tuple[str, str], float] = defaultdict(float)
        fused_docs: dict[tuple[str, str], Document] = {}
        corrected_keys: set[tuple[str, str]] = set()

        def _accumulate(docs: list[Document], weight: float, from_corrected: bool) -> None:
            for rank, doc in enumerate(docs, start=1):
                meta = doc.metadata or {}
                key = (str(meta.get("id", "")), doc.page_content)
                fused_scores[key] += weight / (rrf_k + rank)
                if key not in fused_docs:
                    fused_docs[key] = doc
                if from_corrected:
                    corrected_keys.add(key)

        vector_failed = False

        def _vector_candidates(search_text: str) -> list[Document]:
            nonlocal vector_failed
            if vectorstore is None or embeddings is None or vector_failed:
                return []
            try:
                query_vector = embeddings.embed_query(search_text)
                scored_docs = vectorstore.similarity_search_with_score(
                    query_vector,
                    k=candidate_k,
                )
            except Exception as exc:
                vector_failed = True
                logger.warning(
                    "Query embedding failed for team '%s' (%s); falling back to BM25-only.",
                    team_id,
                    exc,
                )
                return []
            if not scored_docs:
                return []
            max_sim = max(float(score) for _, score in scored_docs)
            if max_sim <= 0.0:
                return []
            cutoff = max(max_sim * 0.65, 0.05)
            return [
                doc
                for doc, score in scored_docs
                if float(score) > 0.0 and float(score) >= cutoff
            ]

        q_tokens = self._ordered_tokens(corrected_query)
        is_unaccented_vietnamese = (
            strip_vietnamese_accents(corrected_query) == corrected_query
            and any(
                tok not in vocab_snapshot and tok in ascii_vocab_snapshot
                for tok in q_tokens
            )
        )
        bm25_weight = 1.5 if (is_unaccented_vietnamese and bm25_docs) else 1.0
        vector_weight = 0.4 if (is_unaccented_vietnamese and bm25_docs) else 1.0

        _accumulate(bm25_docs, weight=bm25_weight, from_corrected=bool(corrections))

        if vectorstore is not None and embeddings is not None:
            vec_corrected_docs = _vector_candidates(corrected_query)
            _accumulate(
                vec_corrected_docs,
                weight=vector_weight,
                from_corrected=bool(corrections),
            )

            if corrected_query.strip().lower() != query.strip().lower():
                vec_raw_docs = _vector_candidates(query)
                _accumulate(
                    vec_raw_docs,
                    weight=0.5 * vector_weight,
                    from_corrected=False,
                )

        sorted_keys = sorted(
            fused_scores.keys(),
            key=lambda key: fused_scores[key],
            reverse=True,
        )
        ranked_keys: list[tuple[str, str]] = []
        overflow_keys: list[tuple[str, str]] = []
        doc_counts: dict[str, int] = defaultdict(int)
        for key in sorted_keys:
            if len(ranked_keys) >= k:
                break
            doc_id = key[0] or f"__chunk__:{key[1]}"
            if doc_counts[doc_id] < effective_cap:
                ranked_keys.append(key)
                doc_counts[doc_id] += 1
            else:
                overflow_keys.append(key)
        if len(ranked_keys) < k and overflow_keys:
            ranked_keys.extend(overflow_keys[: k - len(ranked_keys)])

        results: list[Document] = []
        for key in ranked_keys:
            doc = fused_docs[key]
            metadata = dict(doc.metadata or {})
            if corrections and key in corrected_keys:
                metadata["query_corrections"] = corrections
            results.append(Document(page_content=doc.page_content, metadata=metadata))

        if self._rag_cache_enabled and self._rag_cache_ttl > 0:
            with self._rag_cache_lock:
                self._rag_cache[cache_key] = (
                    time.monotonic() + self._rag_cache_ttl,
                    [Document(page_content=d.page_content, metadata=dict(d.metadata or {})) for d in results],
                )
                self._rag_cache.move_to_end(cache_key)
                while len(self._rag_cache) > self._rag_cache_maxsize:
                    self._rag_cache.popitem(last=False)

        return results
