from __future__ import annotations

import json
import shutil
from pathlib import Path

from app.config import Settings
from app.db import Database
from app.services.backup_service import BackupService
from app.services.orders import OrderService
from app.services.queue import MessengerQueueStore
from app.services.rag_service import RAGService
from tests.conftest import FakeDeterministicEmbeddings


def test_consistent_backup_and_restore_with_active_queue_and_faiss_mismatch(tmp_path: Path) -> None:
    live_dir = tmp_path / "live"
    db_path = live_dir / "chatbot.db"
    faiss_dir = live_dir / "faiss"
    backups_dir = live_dir / "backups"

    emb = FakeDeterministicEmbeddings(dimension=128)
    db = Database(str(db_path))
    try:
        rag = RAGService(db=db, faiss_dir=str(faiss_dir), embedding_model="mini", embeddings=emb)
        db.create_knowledge_item(
            team_id="dtfood",
            title="Yến sào A",
            content="Yến sào chưng sẵn 70ml",
            item_type="document",
        )
        db.bump_knowledge_version("dtfood")
        rag.rebuild_team_index("dtfood")

        # Active queue & outbox items present during backup
        mq = MessengerQueueStore(db)
        mq.enqueue(team_id="dtfood", sender_id="s1", mid="m1", meta_timestamp=1000, payload={"text": "hi"})
        order_svc = OrderService(
            db,
            Settings(_env_file=None, app_env="production", db_path=str(db_path), enable_google_sheet=True),
        )
        order_svc.create_order_atomic(
            team_id="dtfood",
            user_id="u1",
            conversation_id="c1",
            customer_name="Lê Hải",
            phone_number="0399181878",
            address="Thôn Tân Sơn, xã Tân Định, Khánh Hòa",
            product_name="Yến sào A",
            quantity=1,
            total_amount="60.000đ",
        )

        backup_svc = BackupService(db=db, rag_service=rag, backups_dir=str(backups_dir))
        manifest = backup_svc.create_backup(backup_id="b1")
        assert manifest["backup_id"] == "b1"
        assert manifest["teams"]["dtfood"]["faiss_copied"] is True
        assert manifest["teams"]["dtfood"]["knowledge_version"] == 2
    finally:
        db.close()

    # 1. Restore to temporary location -> verify integrity_check & zero rebuild needed when FAISS matches
    restore_dir = tmp_path / "restored_ok"
    res_ok = BackupService.restore_backup(
        backups_dir / "b1",
        target_db_path=restore_dir / "chatbot.db",
        target_faiss_dir=restore_dir / "faiss",
        embeddings=emb,
    )
    assert res_ok["integrity_check"] == "ok"
    assert res_ok["rebuilt_teams"] == []

    # 2. Simulate missing/stale FAISS in backup -> restore detects mismatch & rebuilds from restored DB
    shutil.rmtree(backups_dir / "b1" / "faiss")
    restore_dir2 = tmp_path / "restored_rebuilt"
    res_rebuilt = BackupService.restore_backup(
        backups_dir / "b1",
        target_db_path=restore_dir2 / "chatbot.db",
        target_faiss_dir=restore_dir2 / "faiss",
        embeddings=emb,
    )
    assert res_rebuilt["integrity_check"] == "ok"
    assert res_rebuilt["rebuilt_teams"] == ["dtfood"]

    # Confirm restored DB & FAISS serve queries properly
    r_db = Database(str(restore_dir2 / "chatbot.db"))
    try:
        r_rag = RAGService(db=r_db, faiss_dir=str(restore_dir2 / "faiss"), embedding_model="mini", embeddings=emb)
        docs = r_rag.search("dtfood", "Yến sào")
        assert any("Yến sào" in d.page_content for d in docs)
    finally:
        r_db.close()
