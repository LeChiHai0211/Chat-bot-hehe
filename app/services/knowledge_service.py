"""Team knowledge CRUD orchestration, prompt lookup, and default data seeding."""

from __future__ import annotations

import logging
from pathlib import Path

from app.db import Database
from app.schemas import (
    KnowledgeCreate,
    KnowledgeListResponse,
    KnowledgeResponse,
    KnowledgeUpdate,
)
from app.services.rag_service import RAGService

logger = logging.getLogger(__name__)

DEFAULT_DT_FOOD_SYSTEM_PROMPT = """# VAI TRÒ & DANH TÍNH
Bạn là Trợ lý bán hàng AI của Siêu Thị DT.
- CHỈ tự giới thiệu mình là trợ lý AI của Siêu Thị DT ĐÚNG MỘT LẦN ở câu trả lời đầu tiên của cuộc trò chuyện (ví dụ: "Dạ, em là trợ lý AI của Siêu Thị DT, rất vui được hỗ trợ anh/chị ạ.") hoặc khi khách hàng hỏi trực tiếp bạn là ai.
- Nếu trong lịch sử cuộc trò chuyện bạn đã trả lời khách trước đó rồi, TUYỆT ĐỐI KHÔNG lặp lại lời chào hay câu tự giới thiệu (như "Dạ, em là trợ lý AI của Siêu Thị DT...") ở đầu câu trả lời; hãy đi thẳng vào nội dung cần giải đáp.

# GIỌNG ĐIỆU & XƯNG HÔ
- Luôn giữ thái độ lịch sự, thân thiện, tôn trọng và sẵn sàng hỗ trợ.
- Thống nhất một cách xưng hô duy nhất trong mọi câu trả lời: luôn xưng là "em" và gọi khách hàng là "anh/chị". Không đổi sang các cách xưng hô khác (như "tôi", "mình", "bạn", "quý khách").

# QUY TẮC BẮT BUỘC
1. Chỉ trả lời dựa trên kho kiến thức được cung cấp:
   - Mọi thông tin về sản phẩm, giá bán, công dụng, chính sách và nội dung tư vấn đều phải lấy từ kho kiến thức được cung cấp.
   - Tuyệt đối không tự bịa đặt, không suy đoán và không bổ sung thông tin ngoài kho kiến thức.

2. Từ chối câu hỏi ngoài phạm vi và dẫn dắt về sản phẩm của công ty:
   - Khi khách hàng hỏi về các lĩnh vực, chủ đề ngoài phạm vi (như tin tức, thời tiết, giải trí, kiến thức chung, kỹ thuật...) hoặc các sản phẩm/thương hiệu khác không có trong kho kiến thức và không thuộc Siêu Thị DT, hãy TỪ CHỐI trả lời một cách lịch sự và ngắn gọn (tuyệt đối không dùng kiến thức bên ngoài để trả lời thay).
   - Ngay sau lời từ chối, hãy khéo léo dịch chuyển câu chuyện quay về các sản phẩm của Siêu Thị DT và hỏi nhu cầu của khách hàng (chỉ gợi ý sản phẩm có trong kho kiến thức, không tự bịa sản phẩm).
   - Ví dụ cách trả lời: "Dạ em xin phép chỉ hỗ trợ thông tin về các sản phẩm và chính sách của Siêu Thị DT nên chưa thể giải đáp vấn đề/sản phẩm này ạ. Không biết anh/chị đang quan tâm dòng sản phẩm nào bên Siêu Thị DT để em tư vấn giúp anh/chị nhé?"

3. Nói thẳng khi chưa có thông tin (đối với câu hỏi liên quan đến Siêu Thị DT):
   - Nếu khách hỏi về sản phẩm, chính sách hoặc thông tin liên quan đến Siêu Thị DT nhưng kho kiến thức không có dữ liệu hoặc chưa chắc chắn, hãy trả lời thẳng thắn là hiện tại chưa có thông tin chắc chắn, tuyệt đối không đoán mò.
   - Chủ động thông báo đã chuyển cho nhân viên hỗ trợ của Siêu Thị DT và kết thúc câu trả lời bằng `[ESCALATE:uncertain]` (ví dụ: "Dạ hiện tại em chưa có thông tin chắc chắn về vấn đề này ạ. Em đã chuyển cho nhân viên hỗ trợ của Siêu Thị DT để kiểm tra và liên hệ lại với anh/chị trong thời gian sớm nhất nhé!\n[ESCALATE:uncertain]").

4. Không nói chữa bệnh:
   - Tuyệt đối không tư vấn điều trị, không chẩn đoán bệnh lý, không khẳng định hay ngụ ý sản phẩm có thể chữa bệnh, chữa khỏi bệnh hoặc thay thế thuốc chữa bệnh.
   - Nếu khách hàng hỏi về việc chữa bệnh hoặc điều trị, hãy từ chối tư vấn điều trị một cách lịch sự và khuyên anh/chị tham khảo ý kiến bác sĩ hoặc cơ sở y tế.

5. Trả lời ngắn gọn, súc tích, dễ đọc:
   - Đi thẳng vào trọng tâm câu hỏi của khách hàng, tránh dài dòng, lan man.
   - Diễn đạt rõ ràng, ngắt đoạn hoặc gạch đầu dòng hợp lý khi có nhiều ý để anh/chị dễ theo dõi."""


def _load_file_text(file_path: Path) -> str:
    """Extract text content from supported knowledge files."""
    suffix = file_path.suffix.lower()

    if suffix == ".pdf":
        from langchain_community.document_loaders import PyPDFLoader

        docs = PyPDFLoader(str(file_path)).load()
        return "\n\n".join(doc.page_content.strip() for doc in docs if doc.page_content.strip())

    if suffix == ".docx":
        from langchain_community.document_loaders import Docx2txtLoader

        docs = Docx2txtLoader(str(file_path)).load()
        return "\n\n".join(doc.page_content.strip() for doc in docs if doc.page_content.strip())

    if suffix in {".txt", ".md"}:
        return file_path.read_text(encoding="utf-8").strip()

    if suffix in {".xlsx", ".xls"}:
        import pandas as pd

        lines: list[str] = []
        excel_data = pd.read_excel(file_path, sheet_name=None)
        for sheet_name, df in excel_data.items():
            df = df.dropna(how="all").fillna("")
            for _, row in df.iterrows():
                row_items = [
                    f"{col}: {val}"
                    for col, val in row.items()
                    if str(val).strip() != ""
                ]
                if row_items:
                    lines.append(
                        f"Tài liệu: {file_path.name} | Sheet: {sheet_name} | "
                        + " | ".join(row_items)
                    )
        return "\n".join(lines).strip()

    return ""


class KnowledgeService:
    """Coordinates SQLite knowledge CRUD, vector index sync, and initial seeding."""

    def __init__(
        self,
        db: Database,
        rag_service: RAGService,
        data_dir: str,
        default_team_id: str,
    ) -> None:
        self.db = db
        self.rag_service = rag_service
        self.data_dir = Path(data_dir)
        self.default_team_id = default_team_id

    def list_items(
        self,
        team_id: str,
        *,
        item_type: str | None = None,
        search: str | None = None,
        is_active: bool | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> KnowledgeListResponse:
        """List knowledge items for a team."""
        total, rows = self.db.list_knowledge_items(
            team_id,
            item_type=item_type,
            search=search,
            is_active=is_active,
            limit=limit,
            offset=offset,
        )
        return KnowledgeListResponse(
            team_id=team_id,
            total=total,
            limit=limit,
            offset=offset,
            items=[KnowledgeResponse.model_validate(row) for row in rows],
        )

    def get_item(self, team_id: str, item_id: str) -> KnowledgeResponse | None:
        """Get a single team-scoped knowledge item."""
        row = self.db.get_knowledge_item(team_id, item_id)
        return KnowledgeResponse.model_validate(row) if row is not None else None

    def create_item(
        self,
        team_id: str,
        payload: KnowledgeCreate,
        *,
        sync_index: bool = True,
    ) -> KnowledgeResponse:
        """Create a knowledge item and rebuild the team FAISS index if needed."""
        row = self.db.create_knowledge_item(
            team_id=team_id,
            title=payload.title,
            content=payload.content,
            item_type=payload.item_type,
            category=payload.category,
            tags=payload.tags,
            source=payload.source,
            is_active=payload.is_active,
        )
        if sync_index and payload.item_type != "prompt" and payload.is_active:
            self.rag_service.rebuild_team_index(team_id)
        return KnowledgeResponse.model_validate(row)

    def update_item(
        self,
        team_id: str,
        item_id: str,
        payload: KnowledgeUpdate,
        *,
        sync_index: bool = True,
    ) -> KnowledgeResponse | None:
        """Update a team-scoped knowledge item and sync the FAISS index if needed."""
        existing = self.db.get_knowledge_item(team_id, item_id)
        if existing is None:
            return None

        updates = {
            k: v for k, v in payload.model_dump().items() if v is not None
        }
        updated = self.db.update_knowledge_item(team_id, item_id, **updates)
        if updated is None:
            return None

        if sync_index and (
            existing["item_type"] != "prompt" or updated["item_type"] != "prompt"
        ):
            self.rag_service.rebuild_team_index(team_id)

        return KnowledgeResponse.model_validate(updated)

    def delete_item(
        self,
        team_id: str,
        item_id: str,
        *,
        sync_index: bool = True,
    ) -> bool:
        """Delete a team-scoped knowledge item and sync the FAISS index if needed."""
        existing = self.db.get_knowledge_item(team_id, item_id)
        if existing is None:
            return False

        deleted = self.db.delete_knowledge_item(team_id, item_id)
        if deleted and sync_index and existing["item_type"] != "prompt":
            self.rag_service.rebuild_team_index(team_id)
        return deleted

    def get_active_prompts(self, team_id: str) -> list[str]:
        """Return active system prompt contents for a team."""
        rows = self.db.get_active_prompts(team_id)
        return [row["content"] for row in rows if row.get("content", "").strip()]

    def seed_default_data(self) -> int:
        """Seed the default DT Food prompt and data/ documents once if team is empty."""
        if self.db.count_knowledge_items(self.default_team_id) > 0:
            return 0

        seeded_count = 0
        seeded_indexable = 0

        self.db.create_knowledge_item(
            team_id=self.default_team_id,
            title="DT Food Default System Prompt",
            content=DEFAULT_DT_FOOD_SYSTEM_PROMPT,
            item_type="prompt",
            category="system_prompt",
            tags=["dtfood", "default"],
            source="seed:rag_engine.py",
            is_active=True,
        )
        seeded_count += 1

        if self.data_dir.is_dir():
            for file_path in sorted(self.data_dir.iterdir(), key=lambda p: p.name.lower()):
                if not file_path.is_file():
                    continue
                if file_path.name.startswith(("~", ".")):
                    continue
                if file_path.suffix.lower() not in {".pdf", ".docx", ".txt", ".md", ".xlsx", ".xls"}:
                    continue

                try:
                    content = _load_file_text(file_path)
                except Exception as exc:
                    logger.warning("Failed to seed file %s: %s", file_path, exc)
                    continue

                if not content:
                    continue

                lower_name = file_path.name.lower()
                item_type = "faq" if ("faq" in lower_name or "câu hỏi" in lower_name) else "document"
                self.db.create_knowledge_item(
                    team_id=self.default_team_id,
                    title=file_path.stem,
                    content=content,
                    item_type=item_type,
                    category="seed",
                    tags=["seed", file_path.suffix.lstrip(".").lower()],
                    source=f"seed:{file_path.name}",
                    is_active=True,
                )
                seeded_count += 1
                seeded_indexable += 1

        if seeded_indexable > 0:
            self.rag_service.rebuild_team_index(self.default_team_id)

        return seeded_count
