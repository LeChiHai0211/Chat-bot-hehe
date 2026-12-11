"""Per-team FAISS vector store management and semantic retrieval."""

from __future__ import annotations

import re
import shutil
import threading
from collections import defaultdict
from pathlib import Path
from typing import Any

from langchain_community.vectorstores import FAISS
from langchain_core.documents import Document
from langchain_core.embeddings import Embeddings
from langchain_huggingface import HuggingFaceEmbeddings
from langchain_text_splitters import RecursiveCharacterTextSplitter

from app.db import Database


class RAGService:
    """Manages per-team FAISS vector indexes backed by SQLite knowledge items."""

    def __init__(
        self,
        db: Database,
        faiss_dir: str,
        embedding_model: str,
        embeddings: Embeddings | None = None,
    ) -> None:
        self.db = db
        self.faiss_dir = Path(faiss_dir)
        self.embedding_model = embedding_model
        self._embeddings: Embeddings | None = embeddings
        self._embed_lock = threading.Lock()
        self._locks_guard = threading.Lock()
        self._team_locks: dict[str, threading.Lock] = defaultdict(threading.Lock)
        self._indexes: dict[str, FAISS] = {}
        self._splitter = RecursiveCharacterTextSplitter(
            chunk_size=1000,
            chunk_overlap=200,
        )

    def _get_team_lock(self, team_id: str) -> threading.Lock:
        with self._locks_guard:
            return self._team_locks[team_id]

    def _get_embeddings(self) -> Embeddings:
        if self._embeddings is not None:
            return self._embeddings
        with self._embed_lock:
            if self._embeddings is None:
                self._embeddings = HuggingFaceEmbeddings(model_name=self.embedding_model)
            return self._embeddings

    def _team_index_dir(self, team_id: str) -> Path:
        safe_team = re.sub(r"[^A-Za-z0-9._-]", "_", team_id.strip()) or "default"
        return self.faiss_dir / safe_team

    def _rebuild_team_index_unlocked(self, team_id: str) -> int:
        """Rebuild and persist the FAISS index for ``team_id`` (caller holds team lock)."""
        items = self.db.get_active_indexable_items(team_id)
        index_dir = self._team_index_dir(team_id)

        if not items:
            self._indexes.pop(team_id, None)
            if index_dir.exists():
                shutil.rmtree(index_dir, ignore_errors=True)
            return 0

        raw_docs: list[Document] = []
        for item in items:
            text = f"{item['title']}\n\n{item['content']}".strip()
            if not text:
                continue
            raw_docs.append(
                Document(
                    page_content=text,
                    metadata={
                        "id": item["id"],
                        "title": item["title"],
                        "item_type": item["item_type"],
                        "team_id": team_id,
                    },
                )
            )

        chunks = self._splitter.split_documents(raw_docs) if raw_docs else []
        if not chunks:
            self._indexes.pop(team_id, None)
            if index_dir.exists():
                shutil.rmtree(index_dir, ignore_errors=True)
            return 0

        vectorstore = FAISS.from_documents(
            documents=chunks,
            embedding=self._get_embeddings(),
        )
        index_dir.mkdir(parents=True, exist_ok=True)
        vectorstore.save_local(str(index_dir))
        self._indexes[team_id] = vectorstore
        return len(chunks)

    def rebuild_team_index(self, team_id: str) -> int:
        """Rebuild and persist the FAISS index for ``team_id`` from active non-prompt items."""
        lock = self._get_team_lock(team_id)
        with lock:
            return self._rebuild_team_index_unlocked(team_id)

    def search(self, team_id: str, query: str, k: int = 8) -> list[Document]:
        """Search a team's FAISS index and return top-k matching Documents."""
        if not query or not query.strip() or k <= 0:
            return []

        lock = self._get_team_lock(team_id)
        with lock:
            vectorstore = self._indexes.get(team_id)
            if vectorstore is None:
                index_dir = self._team_index_dir(team_id)
                if (index_dir / "index.faiss").exists():
                    vectorstore = FAISS.load_local(
                        str(index_dir),
                        self._get_embeddings(),
                        allow_dangerous_deserialization=True,
                    )
                    self._indexes[team_id] = vectorstore
                else:
                    rebuilt = self._rebuild_team_index_unlocked(team_id)
                    if rebuilt <= 0:
                        return []
                    vectorstore = self._indexes.get(team_id)
                    if vectorstore is None:
                        return []

            return vectorstore.similarity_search(query, k=k)
