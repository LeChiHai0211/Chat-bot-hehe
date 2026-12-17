"""Focused tests for lightweight packaging, embedding routing, non-blocking startup, and index.json backup/restore."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.db import Database
from app.main import create_app
from app.schemas import KnowledgeCreate
from app.services.backup_service import BackupService
from app.services.embeddings import HuggingFaceInferenceEmbeddings
from app.services.knowledge_service import KnowledgeService
from app.services.rag_service import VECTOR_INDEX_FILENAME, RAGService
from tests.conftest import FakeDeterministicEmbeddings


def test_import_app_main_and_rag_service_does_not_load_heavy_ml_libs() -> None:
    """Importing app.main and app.services.rag_service must keep heavy ML modules unloaded."""
    code = (
        "import sys, app.main, app.services.rag_service; "
        "heavy = ('torch', 'sentence_transformers', 'langchain_huggingface', 'faiss'); "
        "loaded = [m for m in heavy if m in sys.modules]; "
        "assert not loaded, f'Unexpected heavy modules loaded: {loaded}'"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"


def test_embedding_provider_defaults_normalization_and_huggingface_routing(tmp_path: Path) -> None:
    """Default provider is 'none', 'local' -> 'huggingface_local', and 'huggingface' routes remotely."""
    default_settings = Settings(_env_file=None)
    assert default_settings.embedding_provider == "none"

    local_alias = Settings(_env_file=None, embedding_provider="local")
    assert local_alias.embedding_provider == "huggingface_local"

    local_explicit = Settings(_env_file=None, embedding_provider="huggingface_local")
    assert local_explicit.embedding_provider == "huggingface_local"

    storage_dir = tmp_path / "storage"
    remote_hf_settings = Settings(
        _env_file=None,
        app_env="test",
        storage_dir=str(storage_dir),
        db_path=str(storage_dir / "chatbot.db"),
        faiss_dir=str(storage_dir / "faiss"),
        embedding_provider="huggingface",
        hf_token="hf-remote-token",
        seed_on_startup=False,
        warmup_on_startup=False,
    )
    app = create_app(settings=remote_hf_settings)
    with TestClient(app):
        rag = app.state.rag_service
        assert rag._embedding_provider is None
        embedder = rag._get_embeddings()
        assert isinstance(embedder, HuggingFaceInferenceEmbeddings)
        assert rag._embedding_metadata()["provider"] == "huggingface"


def test_production_non_blocking_startup_and_health_readiness(
    tmp_path: Path, monkeypatch
) -> None:
    """In production, slow seed/warmup runs in background so /health is 200 immediately and /health/ready tracks warmup."""
    seed_started = threading.Event()
    release_startup = threading.Event()

    def slow_seed(self) -> int:
        seed_started.set()
        release_startup.wait(timeout=5.0)
        return 0

    def slow_warmup(self, team_id: str) -> None:
        release_startup.wait(timeout=5.0)

    monkeypatch.setattr(KnowledgeService, "seed_default_data", slow_seed)
    monkeypatch.setattr(RAGService, "warmup", slow_warmup)

    storage_dir = tmp_path / "prod_storage"
    prod_settings = Settings(
        _env_file=None,
        app_env="production",
        storage_dir=str(storage_dir),
        db_path=str(storage_dir / "chatbot.db"),
        faiss_dir=str(storage_dir / "faiss"),
        embedding_provider="none",
        seed_on_startup=True,
        warmup_on_startup=True,
        messenger_sync_drain_in_test=False,
        order_sync_dispatch_in_test=False,
    )
    app = create_app(settings=prod_settings)

    t0 = time.monotonic()
    with TestClient(app) as tc:
        startup_elapsed = time.monotonic() - t0
        assert startup_elapsed < 1.5, f"Lifespan blocked for {startup_elapsed:.3f}s"

        health_res = tc.get("/health")
        assert health_res.status_code == 200
        assert health_res.json() == {"status": "ok"}

        assert seed_started.wait(timeout=2.0), "Background startup task did not begin"

        not_ready_res = tc.get("/health/ready")
        assert not_ready_res.status_code == 503
        not_ready_body = not_ready_res.json()
        assert not_ready_body["status"] == "not_ready"
        assert not_ready_body["checks"]["startup_warmup"]["ready"] is False

        release_startup.set()
        assert app.state.startup_warmup_done.wait(timeout=3.0), "Startup warmup did not finish"

        ready_res = tc.get("/health/ready")
        assert ready_res.status_code == 200
        ready_body = ready_res.json()
        assert ready_body["status"] == "ready"
        assert ready_body["checks"]["startup_warmup"] == {"ready": True, "status": "ready"}


def test_versioned_index_json_rebuild_rollback_and_backup_restore(tmp_path: Path) -> None:
    """Versioned index.json rebuild, rollback, and BackupService create_backup/restore_backup work end-to-end."""
    live_dir = tmp_path / "live"
    backups_dir = tmp_path / "backups"
    restore_dir = tmp_path / "restored"
    emb = FakeDeterministicEmbeddings(dimension=64)

    db = Database(str(live_dir / "chatbot.db"))
    try:
        rag = RAGService(
            db=db,
            faiss_dir=str(live_dir / "faiss"),
            embedding_model="fake-64",
            embeddings=emb,
        )
        ks = KnowledgeService(
            db=db,
            rag_service=rag,
            data_dir=str(live_dir / "data"),
            default_team_id="dtfood",
        )
        ks.create_item(
            "dtfood",
            KnowledgeCreate(
                title="Yến sào v1",
                content="Yến sào hũ 70ml phiên bản một",
                item_type="document",
            ),
        )
        ks.create_item(
            "dtfood",
            KnowledgeCreate(
                title="Hạt điều v2",
                content="Hạt điều rang muối phiên bản hai",
                item_type="document",
            ),
        )

        team_dir = live_dir / "faiss" / "dtfood"
        assert (team_dir / "index_v1" / VECTOR_INDEX_FILENAME).exists()
        assert (team_dir / "index_v2" / VECTOR_INDEX_FILENAME).exists()
        assert (team_dir / VECTOR_INDEX_FILENAME).exists()
        ptr_v2 = json.loads((team_dir / "current.json").read_text(encoding="utf-8"))
        assert ptr_v2["active_version"] == 2
        assert ptr_v2["previous_version"] == 1

        # Create backup while active_version == 2
        backup_svc = BackupService(db=db, rag_service=rag, backups_dir=str(backups_dir))
        manifest = backup_svc.create_backup(backup_id="snap_v2")
        assert manifest["teams"]["dtfood"]["active_index_version"] == 2
        assert manifest["teams"]["dtfood"]["faiss_copied"] is True
        assert (backups_dir / "snap_v2" / "faiss" / "dtfood" / "index_v2" / VECTOR_INDEX_FILENAME).exists()

        # Rollback live index to v1
        assert rag.rollback_team_index("dtfood") == 1
        ptr_v1 = json.loads((team_dir / "current.json").read_text(encoding="utf-8"))
        assert ptr_v1["active_version"] == 1
        assert db.get_team_state("dtfood")["active_index_version"] == 1
    finally:
        db.close()

    # Restore backup snap_v2 and verify index.json is restored without rebuilding
    restore_result = BackupService.restore_backup(
        backups_dir / "snap_v2",
        target_db_path=restore_dir / "chatbot.db",
        target_faiss_dir=restore_dir / "faiss",
        embedding_model="fake-64",
        embeddings=emb,
    )
    assert restore_result["integrity_check"] == "ok"
    assert restore_result["rebuilt_teams"] == []
    restored_team_dir = restore_dir / "faiss" / "dtfood"
    assert (restored_team_dir / "index_v2" / VECTOR_INDEX_FILENAME).exists()

    restored_db = Database(str(restore_dir / "chatbot.db"))
    try:
        restored_rag = RAGService(
            db=restored_db,
            faiss_dir=str(restore_dir / "faiss"),
            embedding_model="fake-64",
            embeddings=emb,
        )
        restored_rag.warmup("dtfood")
        docs = restored_rag.search("dtfood", "Hạt điều rang muối", k=3)
        assert any("Hạt điều rang muối" in d.page_content for d in docs)
    finally:
        restored_db.close()
