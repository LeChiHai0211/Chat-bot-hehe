"""Per-team FAISS vector store management, BM25 lexical index, and RRF hybrid retrieval."""

from __future__ import annotations

import json
import logging
import math
import os
import re
import shutil
import threading
import time
import unicodedata
import uuid
from collections import Counter, OrderedDict, defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from difflib import get_close_matches
from pathlib import Path
from typing import TYPE_CHECKING, Any

from langchain_community.vectorstores import FAISS
from langchain_core.documents import Document
from langchain_core.embeddings import Embeddings
from langchain_huggingface import HuggingFaceEmbeddings
from langchain_text_splitters import RecursiveCharacterTextSplitter

from app.db import Database

if TYPE_CHECKING:
    from app.services.providers.embedding import EmbeddingProvider

logger = logging.getLogger(__name__)


def strip_vietnamese_accents(text: str) -> str:
    """Convert Vietnamese text to accent-stripped lowercase/preserved form."""
    replaced = text.replace("đ", "d").replace("Đ", "D")
    normalized = unicodedata.normalize("NFD", replaced)
    return "".join(ch for ch in normalized if unicodedata.category(ch) != "Mn")


class _E5PrefixEmbeddings(Embeddings):
    """Adds E5 'passage: ' / 'query: ' prefixes when using multilingual-e5 models."""

    def __init__(self, inner: Embeddings) -> None:
        self._inner = inner

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        prefixed = [
            text if text.startswith("passage: ") else f"passage: {text}"
            for text in texts
        ]
        return self._inner.embed_documents(prefixed)

    def embed_query(self, text: str) -> list[float]:
        prefixed = text if text.startswith("query: ") else f"query: {text}"
        return self._inner.embed_query(prefixed)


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
    """Manages per-team FAISS + BM25 indexes backed by SQLite knowledge items."""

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
    }
    _LEXICAL_STOPWORDS_ASCII = {
        strip_vietnamese_accents(word) for word in _LEXICAL_STOPWORDS
    }
    _VI_SYNONYMS: dict[str, tuple[str, ...]] = {
        "bao nhieu": ("gia", "gia ban", "don gia"),
        "nhieu tien": ("gia", "gia ban", "don gia"),
        "ship": ("giao hang", "van chuyen"),
        "phi ship": ("phi giao hang", "phi van chuyen"),
        "tac dung": ("cong dung", "loi ich"),
        "cong dung": ("tac dung", "loi ich"),
        "yen chung": ("yen hu", "yen chung san"),
    }

    def __init__(
        self,
        db: Database,
        faiss_dir: str,
        embedding_model: str,
        embeddings: Embeddings | None = None,
        *,
        embedding_provider: EmbeddingProvider | None = None,
        rag_cache_enabled: bool = True,
        rag_cache_ttl: int = 600,
        rag_cache_maxsize: int = 512,
    ) -> None:
        self.db = db
        self.faiss_dir = Path(faiss_dir)
        self.embedding_model = embedding_model
        self._embeddings: Embeddings | None = embeddings
        self._embedding_provider = embedding_provider
        self._rag_cache_enabled = rag_cache_enabled
        self._rag_cache_ttl = max(0, int(rag_cache_ttl))
        self._rag_cache_maxsize = max(1, int(rag_cache_maxsize))
        self._embed_lock = threading.Lock()
        self._locks_guard = threading.Lock()
        self._team_locks: dict[str, threading.Lock] = defaultdict(threading.Lock)
        self._indexes: dict[str, FAISS] = {}
        self._loaded_index_meta: dict[str, dict[str, Any]] = {}
        self._team_vocabulary: dict[str, set[str]] = {}
        self._team_ascii_vocabulary: dict[str, set[str]] = {}
        self._team_chunks: dict[str, list[Document]] = {}
        self._team_bm25: dict[str, _BM25Corpus] = {}
        self._rag_cache: OrderedDict[tuple[Any, ...], tuple[float, list[Document]]] = OrderedDict()
        self._rag_cache_lock = threading.Lock()
        self._splitter = RecursiveCharacterTextSplitter(
            chunk_size=1000,
            chunk_overlap=150,
            separators=["\n\n", "\n", ". ", " ", ""],
        )
        self._faq_splitter = RecursiveCharacterTextSplitter(
            chunk_size=1200,
            chunk_overlap=150,
            separators=["\n\n", "\n", ". ", " ", ""],
        )

    def _get_team_lock(self, team_id: str) -> threading.Lock:
        with self._locks_guard:
            return self._team_locks[team_id]

    def _get_embeddings(self) -> Embeddings:
        if self._embeddings is not None:
            return self._embeddings
        with self._embed_lock:
            if self._embeddings is None:
                if self._embedding_provider is not None:
                    self._embeddings = self._embedding_provider.as_langchain_embeddings()
                else:
                    base_embeddings = HuggingFaceEmbeddings(
                        model_name=self.embedding_model,
                        model_kwargs={"device": "cpu"},
                        encode_kwargs={"normalize_embeddings": True},
                    )
                    if "e5" in self.embedding_model.lower():
                        self._embeddings = _E5PrefixEmbeddings(base_embeddings)
                    else:
                        self._embeddings = base_embeddings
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
        return {
            "provider": "huggingface",
            "model": self.embedding_model,
            "dimension": None,
            "normalize_embeddings": True,
        }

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

    def _load_versioned_index(self, team_id: str, team_dir: Path) -> tuple[FAISS, dict[str, Any]] | None:
        current_path = team_dir / "current.json"
        pointer = self._read_json(current_path)
        if pointer is None:
            # Backward-compatible read of legacy unversioned index if present.
            if (team_dir / "index.faiss").exists():
                vs = FAISS.load_local(
                    str(team_dir),
                    self._get_embeddings(),
                    allow_dangerous_deserialization=True,
                )
                return vs, {"index_version": 0, "knowledge_version": 0, "legacy": True}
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
            if not (ver_dir / "index.faiss").exists():
                continue
            meta = self._read_json(ver_dir / "meta.json") or {}
            try:
                vs = FAISS.load_local(
                    str(ver_dir),
                    self._get_embeddings(),
                    allow_dangerous_deserialization=True,
                )
                if ver != pointer.get("active_version"):
                    logger.warning(
                        "Recovered team=%s FAISS index by falling back from v%s to v%s",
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
                logger.warning("Failed loading FAISS %s for team=%s: %s", ver_dir, team_id, exc)
                continue
        return None

    def warmup(self, team_id: str | None = None) -> None:
        """Preload embedding weights and optionally load a team's FAISS/BM25 indexes."""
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
        """Split a knowledge item into structure-aware chunks shared by FAISS and BM25."""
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

        raw_text = f"{title}\n\n{content}".strip() if title and content else (title or content)
        split_docs = self._splitter.split_documents(
            [Document(page_content=raw_text, metadata=dict(metadata))]
        )
        result_docs: list[Document] = []
        for idx, chunk in enumerate(split_docs):
            chunk_text = chunk.page_content.strip()
            if idx > 0 and title and not chunk_text.startswith(f"[{title}]") and not chunk_text.startswith(title):
                chunk_text = f"[{title}]\n{chunk_text}"
            result_docs.append(Document(page_content=chunk_text, metadata=dict(metadata)))
        return result_docs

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

    def _get_team_chunks(self, team_id: str) -> list[Document]:
        chunks = self._team_chunks.get(team_id)
        if chunks is None:
            items = self.db.get_active_indexable_items(team_id)
            chunks = self._build_chunks_for_items(items, team_id)
            self._team_chunks[team_id] = chunks
            self._team_bm25[team_id] = self._build_bm25_corpus(chunks)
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

    def _rebuild_team_index_unlocked(self, team_id: str) -> int:
        """Rebuild and persist a versioned FAISS + BM25 index via staging + atomic switch."""
        items = self.db.get_active_indexable_items(team_id)
        team_dir = self._team_index_dir(team_id)
        team_state = self.db.get_team_state(team_id)
        knowledge_version = int(team_state["knowledge_version"])
        self._invalidate_team_rag_cache(team_id)

        if not items:
            self._indexes.pop(team_id, None)
            self._loaded_index_meta.pop(team_id, None)
            self._team_vocabulary.pop(team_id, None)
            self._team_ascii_vocabulary.pop(team_id, None)
            self._team_chunks.pop(team_id, None)
            self._team_bm25.pop(team_id, None)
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
                for fname in ("index.faiss", "index.pkl"):
                    (team_dir / fname).unlink(missing_ok=True)
            self.db.set_active_index_version(team_id, 0)
            return 0

        self._populate_vocabularies(team_id, items)
        chunks = self._build_chunks_for_items(items, team_id)
        self._team_chunks[team_id] = chunks
        self._team_bm25[team_id] = self._build_bm25_corpus(chunks)

        if not chunks:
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
                for fname in ("index.faiss", "index.pkl"):
                    (team_dir / fname).unlink(missing_ok=True)
            self.db.set_active_index_version(team_id, 0)
            return 0

        team_dir.mkdir(parents=True, exist_ok=True)
        self._cleanup_orphaned_staging(team_dir)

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
            embeddings = self._get_embeddings()
            vectorstore = FAISS.from_documents(documents=chunks, embedding=embeddings)
            staging_dir.mkdir(parents=True, exist_ok=True)
            vectorstore.save_local(str(staging_dir))

            actual_dim = int(getattr(vectorstore.index, "d", 0))
            actual_count = int(getattr(vectorstore.index, "ntotal", 0))
            if actual_dim <= 0 or actual_count != len(chunks):
                raise RuntimeError(
                    f"FAISS verification failed: dim={actual_dim}, ntotal={actual_count}, expected={len(chunks)}"
                )

            emb_meta = self._embedding_metadata()
            configured_dim = emb_meta.get("dimension")
            if configured_dim is not None and actual_dim != int(configured_dim):
                raise RuntimeError(
                    f"FAISS dimension mismatch: index={actual_dim}, provider={configured_dim}"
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

            # Verify staging index can be loaded cleanly and answers a probe query before switching.
            verified_vs = FAISS.load_local(
                str(staging_dir),
                embeddings,
                allow_dangerous_deserialization=True,
            )
            probe_results = verified_vs.similarity_search_with_score("yến sào", k=1)
            if not probe_results:
                raise RuntimeError("FAISS verification probe query returned no results.")

            os.replace(str(staging_dir), str(target_dir))
            had_unversioned_legacy = (team_dir / "index.faiss").exists() and not current_path.exists()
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
                # Keep root index.faiss/index.pkl mirrored atomically for backward-compatible readers
                # only when we are not overwriting a pre-existing unversioned legacy index.
                for fname in ("index.faiss", "index.pkl"):
                    src_f = target_dir / fname
                    dst_f = team_dir / fname
                    tmp_f = team_dir / f"{fname}.{uuid.uuid4().hex[:8]}.tmp"
                    if src_f.exists():
                        try:
                            shutil.copy2(src_f, tmp_f)
                            os.replace(str(tmp_f), str(dst_f))
                        except PermissionError:
                            tmp_f.unlink(missing_ok=True)

            self._indexes[team_id] = verified_vs
            self._loaded_index_meta[team_id] = meta_payload
            self.db.set_active_index_version(team_id, next_ver)

            keep = {next_ver}
            if prev_ver is not None:
                keep.add(prev_ver)
            self._prune_old_versions(team_dir, keep)
            return len(chunks)
        except Exception:
            shutil.rmtree(staging_dir, ignore_errors=True)
            raise

    def rollback_team_index(self, team_id: str) -> int | None:
        """Roll back ``team_id``'s active FAISS index to ``previous_version`` if available."""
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
            if not (prev_dir / "index.faiss").exists():
                return None

            meta = self._read_json(prev_dir / "meta.json") or {}
            verified_vs = FAISS.load_local(
                str(prev_dir),
                self._get_embeddings(),
                allow_dangerous_deserialization=True,
            )
            self._atomic_write_json(
                current_path,
                {
                    "active_version": prev_ver,
                    "previous_version": pointer.get("active_version"),
                    "knowledge_version": meta.get("knowledge_version", 1),
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                },
            )
            self._indexes[team_id] = verified_vs
            self._loaded_index_meta[team_id] = meta
            self.db.set_active_index_version(team_id, prev_ver)
            self._invalidate_team_rag_cache(team_id)
            return prev_ver

    def rebuild_team_index(self, team_id: str) -> int:
        """Rebuild and persist the FAISS + BM25 index for ``team_id`` from active non-prompt items."""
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
    ) -> list[Document]:
        """Search a team's BM25 + FAISS indexes via Reciprocal Rank Fusion (RRF)."""
        if not query or not query.strip() or k <= 0:
            return []

        lock = self._get_team_lock(team_id)
        with lock:
            team_state = self.db.get_team_state(team_id)
            knowledge_version = int(team_state["knowledge_version"])
            vectorstore = self._indexes.get(team_id)
            loaded_meta = self._loaded_index_meta.get(team_id, {})

            if vectorstore is None:
                team_dir = self._team_index_dir(team_id)
                loaded = self._load_versioned_index(team_id, team_dir)
                if loaded is not None:
                    vectorstore, loaded_meta = loaded
                    self._indexes[team_id] = vectorstore
                    self._loaded_index_meta[team_id] = loaded_meta
                else:
                    rebuilt = self._rebuild_team_index_unlocked(team_id)
                    if rebuilt <= 0:
                        return []
                    vectorstore = self._indexes.get(team_id)
                    loaded_meta = self._loaded_index_meta.get(team_id, {})
                    if vectorstore is None:
                        return []
            elif (
                not loaded_meta.get("legacy")
                and int(loaded_meta.get("knowledge_version", 0)) < knowledge_version
            ):
                # Avoid serving stale versioned index when knowledge_version moved ahead.
                rebuilt = self._rebuild_team_index_unlocked(team_id)
                if rebuilt <= 0:
                    return []
                vectorstore = self._indexes.get(team_id)
                loaded_meta = self._loaded_index_meta.get(team_id, {})
                if vectorstore is None:
                    return []

            index_version = int(loaded_meta.get("index_version", 0))
            cache_key = (
                team_id,
                knowledge_version,
                index_version,
                query.strip().lower(),
                (typo_query or "").strip().lower(),
                k,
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

            def _faiss_candidates(search_text: str) -> list[Document]:
                scored_docs = vectorstore.similarity_search_with_score(
                    search_text,
                    k=candidate_k,
                )
                if not scored_docs:
                    return []
                min_dist = min(float(score) for _, score in scored_docs)
                cutoff = max(min_dist * 1.5, 1.5)
                return [
                    doc
                    for doc, score in scored_docs
                    if float(score) <= cutoff
                ]

            bm25_docs = self._bm25_search(
                team_id,
                self._expand_vi_synonyms(corrected_query),
                candidate_k,
            )

            vocabulary, ascii_vocabulary = self._get_team_vocabularies(team_id)
            q_tokens = self._ordered_tokens(corrected_query)
            is_unaccented_vietnamese = (
                strip_vietnamese_accents(corrected_query) == corrected_query
                and any(
                    tok not in vocabulary and tok in ascii_vocabulary
                    for tok in q_tokens
                )
            )
            bm25_weight = 1.5 if (is_unaccented_vietnamese and bm25_docs) else 1.0
            faiss_weight = 0.4 if (is_unaccented_vietnamese and bm25_docs) else 1.0

            _accumulate(bm25_docs, weight=bm25_weight, from_corrected=bool(corrections))

            faiss_corrected_docs = _faiss_candidates(corrected_query)
            _accumulate(faiss_corrected_docs, weight=faiss_weight, from_corrected=bool(corrections))

            if corrected_query.strip().lower() != query.strip().lower():
                faiss_raw_docs = _faiss_candidates(query)
                _accumulate(faiss_raw_docs, weight=0.5 * faiss_weight, from_corrected=False)

            ranked_keys = sorted(
                fused_scores.keys(),
                key=lambda key: fused_scores[key],
                reverse=True,
            )[:k]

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
