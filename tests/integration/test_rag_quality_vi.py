from __future__ import annotations

import time
from pathlib import Path

from app.db import Database
from app.services.rag_service import RAGService
from tests.conftest import FakeDeterministicEmbeddings


def test_rag_vietnamese_synonyms_typos_unaccented_and_multi_intent(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "rag_vi.db"))
    try:
        db.create_knowledge_item(
            team_id="dtfood",
            title="Bảng giá Yến hũ 70ml",
            content="Yến chưng hũ 70ml đơn giá bán lẻ 60.000đ/hũ. Giao hàng toàn quốc, phí vận chuyển 30.000đ.",
            item_type="document",
        )
        db.create_knowledge_item(
            team_id="dtfood",
            title="Hạt điều Bình Phước",
            content="Hạt điều rang muối Bình Phước hộp 500g giá 185.000đ. Lợi ích bổ dưỡng cho tim mạch.",
            item_type="document",
        )

        rag = RAGService(
            db=db,
            faiss_dir=str(tmp_path / "faiss"),
            embedding_model="mini",
            embeddings=FakeDeterministicEmbeddings(dimension=128),
        )
        rag.rebuild_team_index("dtfood")

        t0 = time.perf_counter()
        synonym_docs = rag.search("dtfood", "yến chưng bao nhiêu tiền và phí ship sao ạ", k=2)
        syn_ms = (time.perf_counter() - t0) * 1000
        assert synonym_docs
        assert "70ml" in synonym_docs[0].page_content
        assert syn_ms < 2000

        unaccented_docs = rag.search("dtfood", "hat dieu binh phuoc loi ich gi", k=2)
        assert unaccented_docs
        assert "Hạt điều" in unaccented_docs[0].page_content

        typo_docs = rag.search("dtfood", "sản phẩm hạt điêu", k=2)
        assert typo_docs
        assert "Hạt điều" in typo_docs[0].page_content
    finally:
        db.close()
