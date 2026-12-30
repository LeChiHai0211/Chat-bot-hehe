from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from langchain_core.embeddings import Embeddings

from app.db import Database
from app.schemas import KnowledgeCreate
from app.services.knowledge_service import KnowledgeService
from app.services.providers.embedding import HuggingFaceEmbeddingProvider
from app.services.rag_service import VECTOR_INDEX_FILENAME, RAGService, _E5PrefixEmbeddings, _SimpleVectorStore
from tests.conftest import FakeDeterministicEmbeddings


class _RecordingEmbeddings(Embeddings):
    def __init__(self, dim: int = 64) -> None:
        self._inner = FakeDeterministicEmbeddings(dimension=dim)
        self.doc_calls: list[list[str]] = []
        self.query_calls: list[str] = []

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        self.doc_calls.append(list(texts))
        return self._inner.embed_documents(texts)

    def embed_query(self, text: str) -> list[float]:
        self.query_calls.append(text)
        return self._inner.embed_query(text)


def test_versioned_index_build_meta_and_rollback(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "test.db"))
    try:
        emb = FakeDeterministicEmbeddings(dimension=128)
        rag = RAGService(db=db, faiss_dir=str(tmp_path / "faiss"), embedding_model="mini", embeddings=emb)
        ks = KnowledgeService(db=db, rag_service=rag, data_dir=str(tmp_path / "data"), default_team_id="dtfood")

        ks.create_item("dtfood", KnowledgeCreate(title="Yến sào A", content="Yến sào chưng sẵn 70ml giá 60000đ", item_type="document"))
        team_dir = tmp_path / "faiss" / "dtfood"
        pointer1 = json.loads((team_dir / "current.json").read_text(encoding="utf-8"))
        assert pointer1["active_version"] == 1
        assert pointer1["previous_version"] is None

        meta1 = json.loads((team_dir / "index_v1" / "meta.json").read_text(encoding="utf-8"))
        assert meta1["dimension"] == 128
        assert meta1["vector_count"] == 1
        assert meta1["index_version"] == 1
        assert meta1["knowledge_version"] == 2

        # Second build creates index_v2 and keeps index_v1 for rollback.
        ks.create_item("dtfood", KnowledgeCreate(title="Hạt điều B", content="Hạt điều rang muối 500g giá 185000đ", item_type="document"))
        pointer2 = json.loads((team_dir / "current.json").read_text(encoding="utf-8"))
        assert pointer2["active_version"] == 2
        assert pointer2["previous_version"] == 1
        assert (team_dir / "index_v1" / VECTOR_INDEX_FILENAME).exists()
        assert (team_dir / "index_v2" / VECTOR_INDEX_FILENAME).exists()

        # Rollback back to v1
        rolled = rag.rollback_team_index("dtfood")
        assert rolled == 1
        pointer3 = json.loads((team_dir / "current.json").read_text(encoding="utf-8"))
        assert pointer3["active_version"] == 1
        assert db.get_team_state("dtfood")["active_index_version"] == 1
    finally:
        db.close()


def test_mid_build_failure_preserves_active_index_and_cleans_staging(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "test.db"))
    try:
        emb = FakeDeterministicEmbeddings(dimension=128)
        rag = RAGService(db=db, faiss_dir=str(tmp_path / "faiss"), embedding_model="mini", embeddings=emb)
        db.create_knowledge_item(team_id="dtfood", title="SP1", content="Yến tươi 800g", item_type="document")
        assert rag.rebuild_team_index("dtfood") == 1

        team_dir = tmp_path / "faiss" / "dtfood"
        before_ptr = (team_dir / "current.json").read_text(encoding="utf-8")

        # Simulate failure during build (e.g., dimension mismatch / embedding error)
        class _BrokenEmb(Embeddings):
            def embed_documents(self, texts: list[str]) -> list[list[float]]:
                raise RuntimeError("Simulated embedding crash mid-build")

            def embed_query(self, text: str) -> list[float]:
                raise RuntimeError("Simulated embedding crash mid-build")

        rag._embeddings = _BrokenEmb()
        db.create_knowledge_item(team_id="dtfood", title="SP2", content="Yến hũ 70ml", item_type="document")
        with pytest.raises(RuntimeError, match="Simulated embedding crash"):
            rag.rebuild_team_index("dtfood")

        # Active pointer must remain untouched and no staging_* dir left behind.
        assert (team_dir / "current.json").read_text(encoding="utf-8") == before_ptr
        assert not [p for p in team_dir.iterdir() if p.name.startswith("staging_v")]

        # Restore working embeddings and confirm old index still serves queries.
        rag._embeddings = emb
        docs = rag.search("dtfood", "Yến tươi")
        assert any("Yến tươi" in d.page_content for d in docs)
    finally:
        db.close()


def test_crash_recovery_falls_back_to_previous_version_on_restart(tmp_path: Path) -> None:
    db_path = str(tmp_path / "test.db")
    faiss_dir = tmp_path / "faiss"
    emb = FakeDeterministicEmbeddings(dimension=128)

    db1 = Database(db_path)
    try:
        rag1 = RAGService(db=db1, faiss_dir=str(faiss_dir), embedding_model="mini", embeddings=emb)
        db1.create_knowledge_item(team_id="dtfood", title="Yến sào", content="Yến sào DTNest 70ml", item_type="document")
        rag1.rebuild_team_index("dtfood")
        db1.create_knowledge_item(team_id="dtfood", title="Hạt điều", content="Hạt điều Bình Phước", item_type="document")
        rag1.rebuild_team_index("dtfood")
    finally:
        db1.close()

    # Simulate crash: corrupt active index_v2 and leave orphaned staging_v3
    team_dir = faiss_dir / "dtfood"
    shutil.rmtree(team_dir / "index_v2")
    (team_dir / "staging_v3_dead").mkdir(parents=True, exist_ok=True)

    # Restart app / RAGService
    db2 = Database(db_path)
    try:
        rag2 = RAGService(db=db2, faiss_dir=str(faiss_dir), embedding_model="mini", embeddings=emb)
        rag2.warmup("dtfood")
        assert not (team_dir / "staging_v3_dead").exists()
        ptr = json.loads((team_dir / "current.json").read_text(encoding="utf-8"))
        assert ptr["active_version"] == 1
        docs = rag2.search("dtfood", "Yến sào")
        assert any("Yến sào" in d.page_content for d in docs)
    finally:
        db2.close()


def test_legacy_unversioned_index_read_compatibility(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "test.db"))
    try:
        emb = FakeDeterministicEmbeddings(dimension=128)
        db.create_knowledge_item(team_id="dtfood", title="Legacy", content="Sản phẩm cũ từ index legacy", item_type="document")

        # Write a legacy unversioned index directly at storage/faiss/dtfood/index.json
        team_dir = tmp_path / "faiss" / "dtfood"
        team_dir.mkdir(parents=True, exist_ok=True)
        rag = RAGService(db=db, faiss_dir=str(tmp_path / "faiss"), embedding_model="mini", embeddings=emb)
        chunks = rag._get_team_chunks("dtfood")
        vs = _SimpleVectorStore.from_documents(chunks, emb, embedding_model="mini")
        vs.save(team_dir / VECTOR_INDEX_FILENAME)
        assert not (team_dir / "current.json").exists()

        # Warmup and search must load legacy index without deleting it.
        rag.warmup("dtfood")
        docs = rag.search("dtfood", "index legacy")
        assert any("index legacy" in d.page_content for d in docs)
        assert (team_dir / VECTOR_INDEX_FILENAME).exists()
    finally:
        db.close()


def test_rag_cache_isolated_by_team_and_knowledge_version(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "test.db"))
    try:
        emb = _RecordingEmbeddings(dim=64)
        rag = RAGService(
            db=db,
            faiss_dir=str(tmp_path / "faiss"),
            embedding_model="mini",
            embeddings=emb,
            rag_cache_enabled=True,
            rag_cache_ttl=600,
        )
        ks = KnowledgeService(db=db, rag_service=rag, data_dir=str(tmp_path / "data"), default_team_id="dtfood")

        ks.create_item("dtfood", KnowledgeCreate(title="Yến A", content="Yến chưng 70ml giá 60000đ", item_type="document"))
        ks.create_item("team_b", KnowledgeCreate(title="Cà phê B", content="Cà phê rang xay 500g", item_type="document"))

        q_calls_before = len(emb.query_calls)
        res1 = rag.search("dtfood", "Yến chưng giá bao nhiêu")
        q_calls_after_1 = len(emb.query_calls)
        assert q_calls_after_1 > q_calls_before

        # Repeat exact same query -> cache hit (no new embed_query calls)
        res2 = rag.search("dtfood", "Yến chưng giá bao nhiêu")
        assert len(emb.query_calls) == q_calls_after_1
        assert res1[0].page_content == res2[0].page_content

        # Team B does NOT hit Team A's cache
        res_b = rag.search("team_b", "Yến chưng giá bao nhiêu")
        assert len(emb.query_calls) > q_calls_after_1
        assert all((d.metadata or {}).get("team_id") == "team_b" for d in res_b)

        # Updating knowledge bumps knowledge_version -> invalidates cache
        ks.create_item("dtfood", KnowledgeCreate(title="Yến C", content="Yến tươi 800g giá 1200000đ", item_type="document"))
        q_before_3 = len(emb.query_calls)
        rag.search("dtfood", "Yến chưng giá bao nhiêu")
        assert len(emb.query_calls) > q_before_3
    finally:
        db.close()


def test_e5_prefixes_applied_on_build_and_query(tmp_path: Path) -> None:
    rec = _RecordingEmbeddings(dim=64)
    wrapped = _E5PrefixEmbeddings(rec)
    provider = HuggingFaceEmbeddingProvider(model_name="intfloat/multilingual-e5-small", embeddings=wrapped)

    db = Database(str(tmp_path / "test.db"))
    try:
        rag = RAGService(
            db=db,
            faiss_dir=str(tmp_path / "faiss"),
            embedding_model="intfloat/multilingual-e5-small",
            embedding_provider=provider,
        )
        db.create_knowledge_item(team_id="dtfood", title="Yến sào", content="Yến sào cao cấp", item_type="document")
        rag.rebuild_team_index("dtfood")
        assert any(t.startswith("passage: ") for batch in rec.doc_calls for t in batch)

        rag.search("dtfood", "yến sào")
        assert any(q.startswith("query: ") for q in rec.query_calls)
    finally:
        db.close()


def test_model_or_dimension_mismatch_triggers_auto_rebuild(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "test.db"))
    faiss_dir = tmp_path / "faiss"
    try:
        db.create_knowledge_item(
            team_id="dtfood",
            title="Yến sào",
            content="Yến sào chưng sẵn 70ml giá 60000đ",
            item_type="document",
        )
        old_rag = RAGService(
            db=db,
            faiss_dir=str(faiss_dir),
            embedding_model="old-model",
            embeddings=FakeDeterministicEmbeddings(dimension=64),
        )
        assert old_rag.rebuild_team_index("dtfood") == 1

        new_rag = RAGService(
            db=db,
            faiss_dir=str(faiss_dir),
            embedding_model="gemini-embedding-2",
            embeddings=FakeDeterministicEmbeddings(dimension=128),
        )
        docs = new_rag.search("dtfood", "Yến sào")
        assert any("Yến sào" in d.page_content for d in docs)

        team_dir = faiss_dir / "dtfood"
        pointer = json.loads((team_dir / "current.json").read_text(encoding="utf-8"))
        assert pointer["active_version"] == 2

        meta = json.loads((team_dir / "index_v2" / "meta.json").read_text(encoding="utf-8"))
        assert meta["model"] == "gemini-embedding-2"
        assert meta["dimension"] == 128
    finally:
        db.close()
