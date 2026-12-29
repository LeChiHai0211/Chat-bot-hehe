"""Idempotent knowledge base cleanup script for local and Docker environments.

Applies safe wording updates, disables internal Section VI doc, removes stale
DT-YS70 conflict rows, replaces '2 file PDF' phrasing in active FAQs, and
rebuilds the team vector index (fast with RAG chunk embedding caching).

Usage:
    uv run python scripts/sync_knowledge_cleanup.py
    docker exec -i chatbot-api python - < scripts/sync_knowledge_cleanup.py
"""

from __future__ import annotations

import re
import sqlite3
import time

from app.config import get_settings
from app.db import Database
from app.schemas import KnowledgeUpdate
from app.services.consultation import KnowledgeCatalogService
from app.services.embeddings import build_embeddings
from app.services.knowledge_service import KnowledgeService
from app.services.rag_service import RAGService

NO_INTERNAL_JARGON_RULE = (
    '- Tuyệt đối không nhắc các cụm vận hành nội bộ (như "đang chuẩn hóa", '
    '"Hội đồng tư vấn", "Báo cáo chuẩn hóa", "biên lợi nhuận") trong câu trả lời gửi khách hàng.'
)

_PDF_REPLACEMENTS: list[tuple[str, str]] = [
    (r"\bTrong\s+2\s+file\s+PDF\s+có\b", "Trong danh mục hiện hành của DT Food có"),
    (r"\b2\s+file\s+PDF\s+chỉ\s+có\b", "danh mục hiện hành của DT Food chỉ có"),
    (r"\b2\s+file\s+PDF\s+chỉ\b", "tài liệu sản phẩm của DT Food chỉ"),
    (r"\b2\s+file\s+PDF\s+không\s+có\b", "hiện danh mục DT Food không có"),
    (r"\b2\s+file\s+PDF\s+cập\s+nhật\b", "tài liệu hiện hành của DT Food"),
    (r"\btrong\s+2\s+file\s+PDF\b", "trong danh mục hiện hành của DT Food"),
    (r"\b2\s+file\s+PDF\b", "danh mục hiện hành của DT Food"),
    (r"\bfile\s+PDF\b", "tài liệu sản phẩm"),
    (r"\bPDF\s+chưa\b", "tài liệu hiện có chưa"),
    (r"\bPDF\s+chỉ\b", "tài liệu hiện có chỉ"),
]


def clean_pdf_wording(text: str) -> str:
    out = text
    for pat, repl in _PDF_REPLACEMENTS:
        out = re.sub(pat, repl, out, flags=re.IGNORECASE)
    return out


def main() -> None:
    t0 = time.monotonic()
    settings = get_settings()
    team_id = settings.default_team_id
    db = Database(settings.db_path)
    rag_service = RAGService(
        db=db,
        faiss_dir=settings.faiss_dir,
        embedding_model=settings.resolved_embedding_model(),
        embeddings_factory=lambda: build_embeddings(settings),
        rag_cache_enabled=settings.rag_cache_enabled,
        rag_cache_ttl=settings.rag_cache_ttl,
    )
    catalog = KnowledgeCatalogService(db, rag_service=rag_service)
    ks = KnowledgeService(
        db=db,
        rag_service=rag_service,
        data_dir=settings.data_dir,
        default_team_id=settings.default_team_id,
        knowledge_catalog=catalog,
    )

    con = sqlite3.connect(settings.db_path)
    con.row_factory = sqlite3.Row
    rows = con.execute(
        "SELECT id, title, item_type, content FROM knowledge_items WHERE team_id = ? AND is_active = 1",
        (team_id,),
    ).fetchall()
    con.close()

    updated_prompt = 0
    disabled_muc6 = 0
    updated_price_doc = 0
    updated_faqs = 0
    need_rebuild = False

    for r in rows:
        item_id = r["id"]
        title = r["title"]
        item_type = r["item_type"]
        content = r["content"] or ""

        if item_type == "document" and title == "Các hạng mục đang chuẩn hóa & lưu ý đối chiếu":
            ks.update_item(team_id, item_id, KnowledgeUpdate(is_active=False), sync_index=False)
            disabled_muc6 += 1
            need_rebuild = True
            print(f"SOFT-DISABLED MUC VI: {item_id}")
            continue

        if item_type == "prompt" and title == "DT Food Default System Prompt":
            new_content = content.replace(
                "đồng thời nêu rõ chỉ số đường huyết (GI) đang trong quá trình chuẩn hóa, không bịa số.",
                "đồng thời nêu rõ hiện chưa có số liệu chỉ số đường huyết (GI) công bố chính thức, không bịa số.",
            )
            if NO_INTERNAL_JARGON_RULE not in new_content:
                new_content = new_content.rstrip() + "\n" + NO_INTERNAL_JARGON_RULE
            if new_content != content:
                ks.update_item(team_id, item_id, KnowledgeUpdate(content=new_content), sync_index=False)
                updated_prompt += 1
                print(f"UPDATED PROMPT: {item_id}")
            continue

        if item_type == "document" and title == "Bảng giá niêm yết & Chương trình khuyến mãi Tháng 12/2026":
            new_content = content.replace(
                "mã DT-YS70 bổ sung từ Báo cáo chuẩn hóa và chưa có trong bảng CTKM T12/2026.",
                "mã DT-YS70 hiện không nằm trong CTKM T12/2026.",
            ).replace(
                "mã DT-YS70 hiện chưa nằm trong bảng CTKM T12/2026.",
                "mã DT-YS70 hiện không nằm trong CTKM T12/2026.",
            )
            new_content = clean_pdf_wording(new_content)
            if new_content != content:
                ks.update_item(team_id, item_id, KnowledgeUpdate(content=new_content), sync_index=False)
                updated_price_doc += 1
                need_rebuild = True
                print(f"UPDATED PRICE DOC: {item_id}")
            continue

        if item_type == "faq" and ("pdf" in content.lower()):
            new_content = clean_pdf_wording(content)
            if new_content != content:
                ks.update_item(team_id, item_id, KnowledgeUpdate(content=new_content), sync_index=False)
                updated_faqs += 1

    # Remove stale legacy DT-YS70 conflict rows
    con = sqlite3.connect(settings.db_path)
    cur = con.execute(
        "DELETE FROM knowledge_conflicts WHERE entity_ref = 'DT-YS70' AND conflict_reason = ?",
        ("Mã bổ sung chưa có trong bảng CTKM T12/2026 chính thức",),
    )
    deleted_stale_conflicts = cur.rowcount
    con.commit()
    con.close()

    rebuilt_chunks = 0
    if need_rebuild or updated_faqs > 0 or deleted_stale_conflicts > 0:
        rebuilt_chunks = rag_service.rebuild_team_index(team_id)
        catalog.import_from_knowledge_items(team_id, prune_orphans=True)

    con = sqlite3.connect(settings.db_path)
    integrity = con.execute("PRAGMA integrity_check").fetchone()[0]
    max_metric = con.execute("SELECT MAX(id) FROM chat_metrics").fetchone()[0]
    remaining_pdf = con.execute(
        "SELECT COUNT(*) FROM knowledge_items WHERE team_id = ? AND is_active = 1 AND lower(content) LIKE '%file pdf%'",
        (team_id,),
    ).fetchone()[0]
    con.close()

    elapsed = time.monotonic() - t0
    print(
        f"SYNC_DONE in {elapsed:.2f}s | prompt={updated_prompt} muc6_disabled={disabled_muc6} "
        f"price_doc={updated_price_doc} faqs_cleaned={updated_faqs} stale_conflicts_deleted={deleted_stale_conflicts} "
        f"rebuilt_chunks={rebuilt_chunks} remaining_file_pdf={remaining_pdf} "
        f"integrity={integrity} max_metric_id={max_metric}"
    )


if __name__ == "__main__":
    main()
