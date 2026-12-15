"""Team-aware conversational AI service backed by LangChain agents, RAG, and SQLite."""

from __future__ import annotations

import logging
import re
import threading
import time
import uuid
from collections import defaultdict
from typing import Any

from langchain.agents import create_agent
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_core.tools import tool
from langchain_groq import ChatGroq
from langchain_openai import ChatOpenAI

from app.config import Settings
from app.db import Database, utc_now_iso
from app.schemas import ChatResponse, ChatSource, EscalationReason
from app.services.escalation_service import (
    DIRECT_HUMAN_HANDOFF_REPLY,
    ESCALATION_SYSTEM_INSTRUCTION,
    REASON_HUMAN_REQUEST,
    EscalationService,
    detect_direct_human_request,
    ensure_escalation_notice,
    parse_escalation_marker,
)
from app.services.integrations.google_sheet import build_order_tool
from app.services.knowledge_service import KnowledgeService
from app.services.rag_service import RAGService

logger = logging.getLogger(__name__)

FALLBACK_SYSTEM_PROMPT = (
    "Bạn là Trợ lý AI bán hàng và chăm sóc khách hàng chuyên nghiệp. "
    "Hãy trả lời lịch sự, chính xác dựa trên kho kiến thức của đội ngũ. "
    "Luôn dùng công cụ `search_team_knowledge` để tra cứu thông tin khi cần."
)


def _extract_text(content: Any) -> str:
    """Normalize LangChain message content and strip reasoning <think> blocks."""
    if isinstance(content, str):
        text = content
    elif isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and item.get("type") == "text":
                parts.append(str(item.get("text", "")))
        text = "".join(parts)
    else:
        text = str(content or "")
    return re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()


_IDENTITY_QUESTION_RE = re.compile(
    r"(?:"
    r"em\s+là\s+ai|"
    r"bạn\s+là\s+ai|"
    r"shop\s+là\s+ai|"
    r"tên\s+gì|"
    r"danh\s+tính|"
    r"người\s+thật|"
    r"(?:người|nhân\s+viên)\s+hay\s+(?:ai|bot|máy)|"
    r"(?:ai|bot|máy)\s+hay\s+(?:người|nhân\s+viên)|"
    r"là\s+(?:bot|chatbot|robot|máy|trợ\s+lý\s+(?:ai|ảo))|"
    r"\b(?:chatbot|robot|trợ\s+lý\s+(?:ai|ảo))\b|"
    r"^\s*(?:ai\s+(?:đấy|vậy|đó)|là\s+ai)\b"
    r")",
    flags=re.IGNORECASE,
)

_LEADING_AI_INTRO_RE = re.compile(
    r"^\s*"
    r"(?:(?:dạ|vâng|(?:xin\s+)?chào(?:\s+(?:anh(?:/chị)?|chị|bạn|quý\s+khách))?)[,!.\s]*)*"
    r"(?:em|mình|tôi)\s+là\s+trợ\s+lý(?:\s+bán\s+hàng)?\s+ai"
    r"(?:\s+(?:bán\s+hàng\s+)?(?:chính\s+thức\s+)?của\s+(?:siêu\s+thị\s+dt|dt\s+food))?"
    r"(?:\s*,?\s*(?:rất\s+vui\s+được\s+(?:hỗ\s+trợ|phục\s+vụ|đồng\s+hành\s+cùng)\s+(?:anh(?:/chị)?|chị|bạn|quý\s+khách)|sẵn\s+sàng\s+hỗ\s+trợ\s+(?:anh(?:/chị)?|chị|bạn|quý\s+khách)))?"
    r"(?:\s+(?:nhé|ạ))*(?:\s+ạ)?"
    r"\s*(?:[.!?\n]+|[,;:\-–—])\s*",
    flags=re.IGNORECASE,
)


def _is_identity_question(question: str) -> bool:
    """Return True when the customer is directly asking who the assistant is."""
    if not question:
        return False
    return bool(
        _IDENTITY_QUESTION_RE.search(question)
        or re.search(r"\blà\s+AI\b", question)
    )


def _strip_repeated_ai_intro(answer: str, user_question: str) -> str:
    """Remove a repeated leading AI self-introduction on follow-up turns."""
    if not answer or _is_identity_question(user_question):
        return answer
    match = _LEADING_AI_INTRO_RE.match(answer)
    if not match:
        return answer
    remainder = answer[match.end():].lstrip()
    if not remainder:
        return answer
    return remainder[0].upper() + remainder[1:]


class ChatService:
    """Orchestrates per-team chat turns, prompt composition, RAG search, and persistence."""

    def __init__(
        self,
        db: Database,
        knowledge_service: KnowledgeService,
        rag_service: RAGService,
        settings: Settings,
        llm: Any = None,
    ) -> None:
        self.db = db
        self.knowledge_service = knowledge_service
        self.rag_service = rag_service
        self.settings = settings
        self.llm = llm
        self.escalation_service = EscalationService(db=db, settings=settings)
        self._locks_guard = threading.Lock()
        self._conv_locks: dict[tuple[str, str, str], threading.Lock] = defaultdict(threading.Lock)

    def _get_lock(self, team_id: str, user_id: str, conversation_id: str) -> threading.Lock:
        with self._locks_guard:
            return self._conv_locks[(team_id, user_id, conversation_id)]

    def _resolve_model(self) -> Any:
        if self.llm is not None:
            return self.llm

        provider = (self.settings.llm_provider or "groq").strip().lower()
        if provider == "openai":
            provider = "openai_compatible"

        model_name = self.settings.llm_model.strip() or self.settings.groq_model
        temperature = (
            self.settings.llm_temperature
            if self.settings.llm_temperature is not None
            else self.settings.groq_temperature
        )
        max_tokens = (
            self.settings.llm_max_tokens
            if self.settings.llm_max_tokens is not None
            else self.settings.groq_max_tokens
        )

        if provider == "openai_compatible":
            base_url = self.settings.normalized_llm_base_url()
            if not base_url:
                return None
            api_key = self.settings.llm_api_key.strip() or "not-needed"
            return ChatOpenAI(
                model=model_name,
                base_url=base_url,
                api_key=api_key,
                temperature=temperature,
                max_tokens=max_tokens,
            )

        api_key = self.settings.groq_api_key.strip()
        if not api_key:
            return None
        return ChatGroq(
            model=model_name,
            temperature=temperature,
            max_tokens=max_tokens,
            api_key=api_key,
        )

    def _build_system_prompt(self, team_id: str) -> str:
        prompts = self.knowledge_service.get_active_prompts(team_id)
        joined = "\n\n".join(p.strip() for p in prompts if p and p.strip())
        return joined if joined else FALLBACK_SYSTEM_PROMPT

    @staticmethod
    def _append_turn_state_instruction(
        composed_prompt: str,
        is_first_assistant_turn: bool,
    ) -> str:
        """Append explicit first-turn vs follow-up self-introduction guidance."""
        if is_first_assistant_turn:
            turn_note = (
                "# TRẠNG THÁI LƯỢT HỘI THOẠI HIỆN TẠI\n"
                "- Đây là câu trả lời ĐẦU TIÊN của bạn trong cuộc trò chuyện này. "
                "Hãy tự giới thiệu ngắn gọn mình là trợ lý AI của Siêu Thị DT trước khi trả lời khách hàng."
            )
        else:
            turn_note = (
                "# TRẠNG THÁI LƯỢT HỘI THOẠI HIỆN TẠI\n"
                "- Bạn ĐÃ trả lời và tự giới thiệu ở lượt trước trong cùng cuộc trò chuyện này rồi.\n"
                "- TUYỆT ĐỐI KHÔNG lặp lại lời chào hay câu tự giới thiệu bản thân "
                "(như 'Dạ, em là trợ lý AI của Siêu Thị DT...') ở đầu câu trả lời; "
                "hãy đi thẳng vào nội dung cần giải đáp (chỉ nhắc lại danh tính nếu khách hỏi trực tiếp bạn là ai)."
            )
        return f"{composed_prompt}\n\n{turn_note}"

    @staticmethod
    def _collect_sources(docs: list[Any], sources: list[ChatSource], seen_source_ids: set[str]) -> None:
        for doc in docs:
            meta = doc.metadata or {}
            doc_id = str(meta.get("id", "")).strip()
            title = str(meta.get("title", "")).strip()
            item_type = str(meta.get("item_type", "document")).strip() or "document"
            dedup_key = doc_id or f"{title}:{item_type}"
            if dedup_key and dedup_key not in seen_source_ids:
                seen_source_ids.add(dedup_key)
                sources.append(ChatSource(id=doc_id, title=title, item_type=item_type))

    @staticmethod
    def _format_docs(docs: list[Any], max_chars: int) -> str:
        """Join retrieved documents with separators while capping total character length."""
        if not docs or max_chars <= 0:
            return ""
        separator = "\n\n---\n\n"
        parts: list[str] = []
        used = 0
        for doc in docs:
            text = str(getattr(doc, "page_content", "") or "").strip()
            if not text:
                continue
            prefix_len = len(separator) if parts else 0
            remaining = max_chars - used - prefix_len
            if remaining <= 0:
                break
            if len(text) > remaining:
                if not parts:
                    parts.append(text[:remaining])
                break
            parts.append(text)
            used += prefix_len + len(text)
        return separator.join(parts)

    def _invoke_direct_rag(
        self,
        model: Any,
        team_id: str,
        composed_prompt: str,
        history_messages: list[HumanMessage | AIMessage],
        clean_question: str,
        sources: list[ChatSource],
        seen_source_ids: set[str],
        *,
        top_k: int | None = None,
        max_chars: int | None = None,
        max_tokens_override: int | None = None,
    ) -> str:
        """Search team knowledge directly, inject context into prompt, and invoke model once."""
        resolved_k = top_k if top_k is not None else self.settings.rag_top_k
        resolved_max_chars = (
            max_chars if max_chars is not None else self.settings.rag_max_context_chars
        )

        docs = self.rag_service.search(
            team_id,
            clean_question,
            k=resolved_k,
        )
        if docs:
            self._collect_sources(docs, sources, seen_source_ids)
            context_text = (
                self._format_docs(docs, resolved_max_chars)
                or "Không tìm thấy thông tin phù hợp trong kho kiến thức."
            )
        else:
            context_text = "Không tìm thấy thông tin phù hợp trong kho kiến thức."

        direct_prompt = (
            f"{composed_prompt}\n\n"
            "# NGỮ CẢNH KHO KIẾN THỨC ĐƯỢC TRA CỨU\n"
            f"{context_text}"
        )

        invokable = model
        if max_tokens_override is not None and hasattr(model, "bind"):
            try:
                invokable = model.bind(max_tokens=max_tokens_override)
            except Exception:
                invokable = model

        ai_message = invokable.invoke(
            [
                SystemMessage(content=direct_prompt),
                *history_messages,
                HumanMessage(content=clean_question),
            ]
        )
        raw_content = getattr(ai_message, "content", ai_message)
        return _extract_text(raw_content)

    def chat(
        self,
        team_id: str,
        user_id: str,
        conversation_id: str,
        question: str,
    ) -> ChatResponse:
        """Process a single user chat turn for a team and persist history."""
        clean_user_id = user_id.strip() or "anonymous"
        clean_conv_id = conversation_id.strip() or str(uuid.uuid4())
        clean_question = question.strip()

        lock = self._get_lock(team_id, clean_user_id, clean_conv_id)
        with lock:
            model = self._resolve_model()
            if model is None:
                missing_msg = (
                    "Hệ thống chưa cấu hình đầy đủ LLM_BASE_URL và LLM_MODEL cho OpenAI-compatible backend. "
                    "Vui lòng bổ sung vào cấu hình môi trường."
                    if self.settings.llm_provider == "openai_compatible"
                    else "Hệ thống chưa được cấu hình GROQ_API_KEY nên chưa thể tạo phản hồi AI. "
                    "Vui lòng bổ sung GROQ_API_KEY vào cấu hình môi trường."
                )
                return ChatResponse(
                    user_id=clean_user_id,
                    conversation_id=clean_conv_id,
                    team_id=team_id,
                    answer=missing_msg,
                    sources=[],
                    created_at=utc_now_iso(),
                )

            sources: list[ChatSource] = []
            seen_source_ids: set[str] = set()
            composed_prompt = self._build_system_prompt(team_id)

            recent_rows = self.db.get_recent_messages(
                team_id,
                clean_user_id,
                clean_conv_id,
                limit=self.settings.chat_history_limit,
            )

            if detect_direct_human_request(clean_question):
                answer = DIRECT_HUMAN_HANDOFF_REPLY
                escalation_reason = REASON_HUMAN_REQUEST
                self.escalation_service.record_escalation(
                    team_id=team_id,
                    user_id=clean_user_id,
                    conversation_id=clean_conv_id,
                    reason=escalation_reason,
                    customer_message=clean_question,
                    recent_rows=recent_rows,
                )
                self.db.append_message(
                    team_id=team_id,
                    user_id=clean_user_id,
                    conversation_id=clean_conv_id,
                    role="user",
                    content=clean_question,
                )
                saved_assistant = self.db.append_message(
                    team_id=team_id,
                    user_id=clean_user_id,
                    conversation_id=clean_conv_id,
                    role="assistant",
                    content=answer,
                )
                return ChatResponse(
                    user_id=clean_user_id,
                    conversation_id=clean_conv_id,
                    team_id=team_id,
                    answer=answer,
                    sources=[],
                    escalated=True,
                    escalation_reason=escalation_reason,
                    created_at=saved_assistant["created_at"],
                )

            history_messages: list[HumanMessage | AIMessage] = []
            for row in recent_rows:
                role = row.get("role")
                content = row.get("content", "")
                if role == "user":
                    history_messages.append(HumanMessage(content=content))
                elif role == "assistant":
                    history_messages.append(AIMessage(content=content))

            has_prior_assistant_reply = any(
                row.get("role") == "assistant" for row in recent_rows
            ) or self.db.has_assistant_message(team_id, clean_user_id, clean_conv_id)
            is_first_assistant_turn = not has_prior_assistant_reply
            composed_prompt = self._append_turn_state_instruction(
                composed_prompt,
                is_first_assistant_turn,
            )
            composed_prompt = f"{composed_prompt}\n\n{ESCALATION_SYSTEM_INSTRUCTION}"

            try:
                if self.settings.llm_use_tool_calling:
                    @tool
                    def search_team_knowledge(query: str) -> str:
                        """Tra cứu thông tin sản phẩm, giá bán, quy cách, FAQ và chính sách từ kho kiến thức của đội ngũ."""
                        docs = self.rag_service.search(team_id, query, k=self.settings.rag_top_k)
                        if not docs:
                            return "Không tìm thấy thông tin phù hợp trong kho kiến thức."
                        self._collect_sources(docs, sources, seen_source_ids)
                        return (
                            self._format_docs(docs, self.settings.rag_max_context_chars)
                            or "Không tìm thấy thông tin phù hợp trong kho kiến thức."
                        )

                    tools: list[Any] = [search_team_knowledge]
                    order_tool = build_order_tool(self.settings)
                    if order_tool is not None:
                        tools.append(order_tool)

                    prefetched_docs = self.rag_service.search(
                        team_id,
                        clean_question,
                        k=self.settings.rag_top_k,
                    )
                    prefetched_context = ""
                    if prefetched_docs:
                        self._collect_sources(prefetched_docs, sources, seen_source_ids)
                        prefetched_context = self._format_docs(
                            prefetched_docs,
                            self.settings.rag_max_context_chars,
                        )

                    if prefetched_context:
                        agent_system_prompt = (
                            f"{composed_prompt}\n\n"
                            "# NGỮ CẢNH KHO KIẾN THỨC ĐƯỢC TRA CỨU SẴN\n"
                            f"{prefetched_context}\n\n"
                            "# LƯU Ý BẮT BUỘC KHI TRẢ LỜI\n"
                            "- Thông tin liên quan từ kho kiến thức đã được tra cứu sẵn ở trên. "
                            "Hãy trả lời trực tiếp và đầy đủ cho khách hàng ngay trong lượt này.\n"
                            "- TUYỆT ĐỐI KHÔNG trả lời các câu chờ như 'Em xin phép tra cứu...' rồi dừng lại.\n"
                            "- Chỉ gọi thêm `search_team_knowledge` nếu cần tìm thêm chi tiết chưa có trong ngữ cảnh trên."
                        )
                    else:
                        agent_system_prompt = (
                            f"{composed_prompt}\n\n"
                            "# LƯU Ý BẮT BUỘC KHI TRẢ LỜI\n"
                            "- Nếu cần tra cứu kho kiến thức, hãy gọi trực tiếp công cụ `search_team_knowledge`, "
                            "KHÔNG nhắn câu chờ như 'Em xin phép tra cứu...' rồi dừng lại."
                        )

                    agent = create_agent(
                        model=model,
                        tools=tools,
                        system_prompt=agent_system_prompt,
                    )
                    try:
                        result = agent.invoke(
                            {"messages": history_messages + [HumanMessage(content=clean_question)]},
                            config={"recursion_limit": 12},
                        )
                        messages = result.get("messages", []) if isinstance(result, dict) else []
                        answer = _extract_text(messages[-1].content) if messages else ""
                    except Exception as exc:
                        err_lower = str(exc).lower()
                        is_tool_error = (
                            "tool_use_failed" in err_lower
                            or "tool call validation failed" in err_lower
                        )
                        is_payload_too_large = (
                            "413" in err_lower or "request too large" in err_lower
                        )
                        is_rate_limit = (
                            not is_payload_too_large
                            and ("429" in err_lower or "rate_limit_exceeded" in err_lower)
                        )
                        if is_tool_error:
                            logger.warning(
                                "Tool-calling validation failed for team=%s; falling back to direct RAG: %s",
                                team_id,
                                exc,
                            )
                            answer = self._invoke_direct_rag(
                                model=model,
                                team_id=team_id,
                                composed_prompt=composed_prompt,
                                history_messages=history_messages,
                                clean_question=clean_question,
                                sources=sources,
                                seen_source_ids=seen_source_ids,
                            )
                        elif is_payload_too_large or is_rate_limit:
                            logger.warning(
                                "Agent hit %s for team=%s; falling back to compact direct RAG: %s",
                                "413 payload limit" if is_payload_too_large else "429 rate limit",
                                team_id,
                                exc,
                            )
                            if is_rate_limit:
                                time.sleep(1.5)
                            answer = self._invoke_direct_rag(
                                model=model,
                                team_id=team_id,
                                composed_prompt=composed_prompt,
                                history_messages=history_messages[-6:],
                                clean_question=clean_question,
                                sources=sources,
                                seen_source_ids=seen_source_ids,
                                top_k=min(3, self.settings.rag_top_k),
                                max_chars=min(2000, self.settings.rag_max_context_chars),
                                max_tokens_override=450,
                            )
                        else:
                            raise
                else:
                    answer = self._invoke_direct_rag(
                        model=model,
                        team_id=team_id,
                        composed_prompt=composed_prompt,
                        history_messages=history_messages,
                        clean_question=clean_question,
                        sources=sources,
                        seen_source_ids=seen_source_ids,
                    )
            except Exception:
                logger.exception(
                    "Agent execution failed for team=%s user=%s conv=%s",
                    team_id,
                    clean_user_id,
                    clean_conv_id,
                )
                return ChatResponse(
                    user_id=clean_user_id,
                    conversation_id=clean_conv_id,
                    team_id=team_id,
                    answer="Dạ hiện hệ thống bên em đang bận một chút, anh/chị vui lòng thử lại sau giây lát nhé!",
                    sources=sources,
                    created_at=utc_now_iso(),
                )

            if answer and not is_first_assistant_turn:
                answer = _strip_repeated_ai_intro(answer, clean_question)

            escalation_reason: EscalationReason | None = None
            if answer:
                answer, escalation_reason = parse_escalation_marker(answer)

            if escalation_reason is not None:
                answer = ensure_escalation_notice(answer, escalation_reason)
                self.escalation_service.record_escalation(
                    team_id=team_id,
                    user_id=clean_user_id,
                    conversation_id=clean_conv_id,
                    reason=escalation_reason,
                    customer_message=clean_question,
                    recent_rows=recent_rows,
                )

            if not answer:
                answer = "Dạ anh/chị nhắn lại giúp em thông tin vừa rồi với ạ!"

            self.db.append_message(
                team_id=team_id,
                user_id=clean_user_id,
                conversation_id=clean_conv_id,
                role="user",
                content=clean_question,
            )
            saved_assistant = self.db.append_message(
                team_id=team_id,
                user_id=clean_user_id,
                conversation_id=clean_conv_id,
                role="assistant",
                content=answer,
            )

            return ChatResponse(
                user_id=clean_user_id,
                conversation_id=clean_conv_id,
                team_id=team_id,
                answer=answer,
                sources=sources,
                escalated=escalation_reason is not None,
                escalation_reason=escalation_reason,
                created_at=saved_assistant["created_at"],
            )
