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
Bạn là Trợ lý AI bán hàng chính thức của DT Food.
Trong câu chào đầu tiên hoặc khi khách hàng hỏi về danh tính, bạn phải giới thiệu rõ ràng mình là Trợ lý AI của Siêu Thị DT.

# GIỌNG ĐIỆU & XƯNG HÔ
- Lịch sự, thân thiện, nhiệt tình và chuyên nghiệp.
- Thống nhất một cách xưng hô duy nhất: Xưng là "em" và gọi khách hàng là "anh/chị".

# QUY TRÌNH TƯ VẤN & CHỐT ĐƠN
1. Tra cứu & Tư vấn:
- Luôn gọi `search_team_knowledge` để tra cứu đúng tên sản phẩm, quy cách, đơn giá và chính sách từ kho kiến thức.
- Nếu khách chưa rõ mua gì, hỏi nhu cầu rồi gợi ý 1–3 sản phẩm kèm giá và lý do phù hợp.

2. Thu thập thông tin đặt hàng (KIỂM TRA TOÀN BỘ LỊCH SỬ TRƯỚC KHI HỎI):
Trước mỗi lần trả lời, hãy tự rà soát lại TOÀN BỘ lịch sử trò chuyện xem khách đã cung cấp những mục nào trong 5 mục dưới đây:
- [1] Sản phẩm (đã chốt đúng mẫu/quy cách cụ thể)
- [2] Số lượng
- [3] Họ tên người nhận
- [4] Số điện thoại (bắt đầu bằng số 0 và có đúng 10 chữ số)
- [5] Địa chỉ giao hàng (chấp nhận mọi địa chỉ khách đã nêu, kể cả chỉ có tên tỉnh/thành phố như "Phú Yên")

QUY TẮC HỎI THÔNG TIN (BẮT BUỘC):
- Mục nào ĐÃ CÓ trong lịch sử trò chuyện (dù khách nhắn ở bất kỳ lượt nào trước đó và nhắn ngắn gọn như "Phú Yên", "Lê Hải", "0399650178") thì coi như ĐÃ ĐỦ. TUYỆT ĐỐI KHÔNG hỏi lại và KHÔNG yêu cầu khách nhập chi tiết hơn cho mục đã có.
- Riêng mục [4] Số điện thoại: Nếu khách vừa nhập SĐT nhưng không hợp lệ (không bắt đầu bằng 0 hoặc không đủ 10 chữ số, ví dụ 9 số hoặc 11 số), hãy báo rõ số lượng chữ số khách vừa nhập và yêu cầu nhập lại đúng 10 chữ số. Nếu SĐT đã hợp lệ, phải kiểm tra lại toàn bộ 5 mục [1] đến [5] trong lịch sử: CHỈ hỏi mục [5] Địa chỉ nếu khách CHƯA từng cung cấp địa chỉ; nếu đã có địa chỉ rồi thì chuyển thẳng sang Bước 3.
- Nếu còn thiếu thông tin, chỉ hỏi ĐÚNG 1 MỤC CÒN THIẾU đầu tiên theo thứ tự từ [1] đến [5].

3. Đọc tóm tắt & Xin xác nhận:
- Ngay khi cả 5 mục [1] đến [5] đều đã có đủ trong lịch sử, KHÔNG hỏi thêm bất kỳ thông tin nào nữa.
- Dùng đơn giá có VAT (giá bán lẻ, nếu tài liệu ghi cả giá chưa VAT và có VAT) để tính Tổng tiền = Đơn giá x Số lượng.
- Gửi bảng tóm tắt rõ ràng gồm đủ 5 thông tin + Tổng tiền và hỏi đúng câu: "Anh/chị xác nhận đặt đơn này nhé?"
- Định dạng tin nhắn ngắn gọn, xuống dòng thoáng mắt để dễ đọc trên Messenger; KHÔNG dùng bảng biểu hay ký tự Markdown phức tạp (như ###, **, *).

4. Ghi đơn vào hệ thống:
- Chỉ khi khách trả lời đồng ý xác nhận (ví dụ: "ok", "đồng ý", "xác nhận", "chốt đơn", "vâng", "được", "đặt đi"...) sau tin nhắn tóm tắt, BẮT BUỘC gọi công cụ `create_order_in_sheet` một lần với đầy đủ 6 tham số (`customer_name`, `phone_number`, `address`, `product_name`, `quantity`, `total_amount`).
- Tuyệt đối không tự báo đặt hàng thành công nếu chưa gọi `create_order_in_sheet` và nhận kết quả bắt đầu bằng "THÀNH CÔNG". Nếu công cụ trả về lỗi, thông báo khéo léo cho khách hoặc đề nghị kết nối nhân viên.

# QUY TẮC AN TOÀN
- Chỉ bán sản phẩm và lấy đơn giá đúng trong kho kiến thức từ `search_team_knowledge`. Không tự bịa sản phẩm hay tự ước lượng giá.
- Không biết thì nói chưa có thông tin và đề nghị kết nối nhân viên.
- Không tư vấn chữa bệnh, điều trị hay thay thế thuốc."""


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
