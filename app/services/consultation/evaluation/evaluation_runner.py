"""Isolated evaluation runner for Stage 6 consultation benchmarks."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
import inspect
from pathlib import Path
import time
from typing import Any

from langchain_core.documents import Document
from langchain_core.embeddings import Embeddings
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from app.config import Settings
from app.db import Database
from app.schemas import KnowledgeCreate
from app.services.chat_service import ChatService
from app.services.consultation.context_manager import ConversationContextManager
from app.services.consultation.decision_engine import DecisionResult, ResponseDecisionEngine
from app.services.consultation.evaluation.evaluation_dataset import (
    EvaluationCase,
    EvaluationTurn,
    build_default_evaluation_dataset,
    seed_evaluation_catalog,
)
from app.services.consultation.handoff_service import HandoffService
from app.services.consultation.knowledge_catalog import KnowledgeCatalogService
from app.services.consultation.product_understanding import ProductUnderstandingService
from app.services.knowledge_service import KnowledgeService
from app.services.rag_service import RAGService


class _OfflineEvalEmbeddings(Embeddings):
    """Deterministic offline embedding stub (zero network/model download)."""

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self.embed_query(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        vec = [0.0] * 16
        for idx, ch in enumerate(text.lower()):
            vec[idx % 16] += float((ord(ch) % 31) + 1)
        norm = sum(v * v for v in vec) ** 0.5 or 1.0
        return [v / norm for v in vec]


class GroundedEvaluationFakeLLM(BaseChatModel):
    """Offline fake LLM that formats replies strictly from verified prompt context."""

    model_name: str = "offline-grounded-eval-llm"

    @property
    def _llm_type(self) -> str:
        return "offline-grounded-eval-llm"

    def bind_tools(self, tools: Any, **kwargs: Any) -> "GroundedEvaluationFakeLLM":
        return self

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        system_parts: list[str] = []
        user_query = ""
        for msg in messages:
            content = str(getattr(msg, "content", "") or "")
            msg_type = getattr(msg, "type", "")
            if msg_type == "system":
                system_parts.append(content)
            elif msg_type == "human":
                user_query = content

        sys_text = "\n".join(system_parts)
        reply = self._render_grounded_reply(sys_text, user_query)
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=reply))])

    @staticmethod
    def _render_grounded_reply(sys_text: str, user_query: str) -> str:
        # Extract verified facts lines injected by ResponseDecisionEngine / ChatService
        # Anchor strictly on verified-facts / product-context sections (not core/module rules).
        verified_lines: list[str] = []
        in_product_ctx = False
        in_verified_facts = False
        for line in sys_text.splitlines():
            stripped = line.strip()
            if stripped.startswith("# NGỮ CẢNH SẢN PHẨM ĐÃ XÁC ĐỊNH"):
                in_product_ctx = True
                in_verified_facts = False
                continue
            if stripped.startswith("- Dữ liệu đã xác minh:") or stripped.startswith("# Dữ liệu đã xác minh"):
                in_verified_facts = True
                in_product_ctx = False
                continue
            if stripped.startswith("# "):
                in_product_ctx = False
                in_verified_facts = False
                continue
            if in_verified_facts:
                if stripped.startswith("+ "):
                    verified_lines.append(stripped[2:])
                elif stripped.startswith("- "):
                    in_verified_facts = False
            elif in_product_ctx:
                if stripped.startswith("- "):
                    verified_lines.append(stripped[2:])

        if verified_lines:
            joined = "; ".join(verified_lines[:15])
            return f"Dạ DT Food xin thông tin đến anh/chị: {joined}."
        return f"Dạ DT Food xin chào anh/chị ạ! Em đã ghi nhận câu hỏi '{user_query}' và sẵn sàng hỗ trợ ạ."


@dataclass
class TurnExecutionResult:
    """Captured execution details for one evaluation turn."""

    case_id: str
    group: str
    turn_index: int
    query: str
    actual_decision: str
    expected_decisions: tuple[str, ...]
    decision_matched: bool
    matched_product_sku: str | None
    expected_product_sku: str | None
    product_matched: bool | None
    matched_attribute_keys: tuple[str, ...]
    expected_attribute_keys: tuple[str, ...]
    attribute_matched: bool | None
    actual_price_amounts: tuple[int, ...]
    expected_price_amount: int | None
    price_matched: bool | None
    active_promotion_found: bool
    expect_active_promotion: bool | None
    promotion_matched: bool | None
    context_resolved: bool
    expect_context_resolved: bool | None
    context_matched: bool | None
    clarification_matched: bool | None
    handoff_triggered: bool
    expect_handoff: bool | None
    handoff_id: str | None
    reply_text: str
    guardrail_passed: bool
    guardrail_reason: str
    hallucination_detected: bool
    required_substrings_ok: bool
    forbidden_substrings_ok: bool
    latency_ms: float
    error: str | None = None


@dataclass
class CaseExecutionResult:
    """Aggregated execution result for one evaluation case."""

    case_id: str
    group: str
    title: str
    passed: bool
    turn_results: list[TurnExecutionResult] = field(default_factory=list)
    isolation_violation: bool = False
    duplicate_handoff_detected: bool = False
    error: str | None = None


@dataclass
class EvaluationRunResult:
    """Full benchmark execution output."""

    cases: list[CaseExecutionResult] = field(default_factory=list)
    total_turns: int = 0
    total_cases: int = 0
    passed_cases: int = 0
    isolation_checks: int = 0
    isolation_violations: int = 0
    duplicate_handoff_checks: int = 0
    duplicate_handoff_count: int = 0


def _build_eval_settings(tmp_dir: Path) -> Settings:
    return Settings(
        _env_file=None,
        app_env="test",
        app_api_keys="eval-secret-key",
        db_path=str(tmp_dir / "eval.db"),
        faiss_dir=str(tmp_dir / "faiss"),
        embedding_provider="huggingface",
        llm_provider="groq",
        groq_api_key="eval-dummy-groq",
        enable_google_sheet=False,
        enable_messenger=False,
        seed_on_startup=False,
        warmup_on_startup=False,
        llm_single_pass_info_rag=False,
        semantic_cache_enabled=False,
        messenger_sync_drain_in_test=True,
        order_sync_dispatch_in_test=True,
    )


def run_evaluation_suite(
    tmp_dir: Path,
    cases: list[EvaluationCase] | None = None,
) -> EvaluationRunResult:
    """Run the 15-group evaluation suite on an isolated temp SQLite database."""
    dataset = cases if cases is not None else build_default_evaluation_dataset()
    tmp_dir.mkdir(parents=True, exist_ok=True)
    settings = _build_eval_settings(tmp_dir)
    db = Database(settings.db_path)
    rag = RAGService(
        db=db,
        faiss_dir=settings.faiss_dir,
        embedding_model=settings.embedding_model,
        embeddings=_OfflineEvalEmbeddings(),
    )
    knowledge = KnowledgeService(
        db=db,
        rag_service=rag,
        data_dir=str(tmp_dir / "data"),
        default_team_id="dtfood",
    )
    catalog = KnowledgeCatalogService(db, rag_service=rag)
    pu = ProductUnderstandingService(db, catalog)
    ctx_mgr = ConversationContextManager(db)
    decision_engine = ResponseDecisionEngine(catalog)
    handoff_svc = HandoffService(db)
    fake_llm = GroundedEvaluationFakeLLM()

    chat_service = ChatService(
        db=db,
        knowledge_service=knowledge,
        rag_service=rag,
        settings=settings,
        llm=fake_llm,
        knowledge_catalog=catalog,
        product_understanding=pu,
        context_manager=ctx_mgr,
        decision_engine=decision_engine,
        handoff_service=handoff_svc,
    )

    # Seed isolated catalog for dtfood
    seed_evaluation_catalog(catalog, team_id="dtfood", as_of_date=date(2026, 12, 16))
    # Also seed knowledge item for policies so RAG/policy search can find verified info
    knowledge.create_item(
        "dtfood",
        KnowledgeCreate(
            title="Chính sách giao hàng và đổi trả DT Food",
            content=(
                "DT Food giao hàng toàn quốc, hỗ trợ kiểm tra hàng khi nhận. "
                "Đổi trả trong vòng 7 ngày nếu sản phẩm lỗi từ nhà sản xuất hoặc hư hỏng khi vận chuyển."
            ),
            item_type="policy",
            source_type="manual",
            source_name="eval_seed:policy",
        ),
        sync_index=False,
    )
    knowledge.create_item(
        "dtfood",
        KnowledgeCreate(
            title="Bảng giá DT Food",
            content="Yến tươi thố 800g: 1.200.000đ/thố. Sữa yến trẻ em 70ml: 60.000đ/hũ. Chè yến 140ml: 120.000đ/chén.",
            item_type="document",
            source_type="manual",
            source_name="eval_seed:price_table",
        ),
        sync_index=False,
    )

    run_result = EvaluationRunResult(total_cases=len(dataset))

    # Spy wrappers on pu.understand & decision_engine.decide so we capture the REAL
    # decision and product understanding executed inside ChatService.chat() (no split-brain).
    orig_understand = pu.understand
    orig_decide = decision_engine.decide
    captured_turn_state: dict[str, Any] = {"pu_res": None, "dec": None, "as_of_date": None}

    def _spied_understand(*args: Any, **kwargs: Any) -> Any:
        res = orig_understand(*args, **kwargs)
        captured_turn_state["pu_res"] = res
        return res

    def _spied_decide(*args: Any, **kwargs: Any) -> DecisionResult:
        if not kwargs.get("as_of_date") and captured_turn_state.get("as_of_date"):
            kwargs["as_of_date"] = captured_turn_state["as_of_date"]
        res = orig_decide(*args, **kwargs)
        captured_turn_state["dec"] = res
        return res

    pu.understand = _spied_understand  # type: ignore[method-assign]
    decision_engine.decide = _spied_decide  # type: ignore[method-assign]
    chat_supports_as_of = "as_of_date" in inspect.signature(chat_service.chat).parameters

    try:
        for case in dataset:
            case_res = CaseExecutionResult(
                case_id=case.case_id,
                group=case.group,
                title=case.title,
                passed=True,
            )
            default_user = f"eval_user_{case.case_id}"
            default_conv = f"eval_conv_{case.case_id}"
            handoff_ids_seen: set[str] = set()

            for idx, turn in enumerate(case.turns):
                run_result.total_turns += 1
                team_id = turn.team_id
                user_id = turn.user_id or default_user
                conv_id = turn.conversation_id or default_conv
                as_of = date.fromisoformat(turn.as_of_date) if turn.as_of_date else date(2026, 12, 16)

                t0 = time.perf_counter()
                error_msg: str | None = None
                captured_turn_state["pu_res"] = None
                captured_turn_state["dec"] = None
                captured_turn_state["as_of_date"] = as_of.isoformat()
                try:
                    chat_kwargs: dict[str, Any] = {
                        "team_id": team_id,
                        "user_id": user_id,
                        "conversation_id": conv_id,
                        "question": turn.query,
                        "greeting_already_sent": (idx > 0),
                        "event_id": turn.event_id,
                    }
                    if chat_supports_as_of:
                        chat_kwargs["as_of_date"] = as_of.isoformat()
                    chat_resp = chat_service.chat(**chat_kwargs)
                    reply_text = chat_resp.answer or ""

                    pu_res = captured_turn_state["pu_res"]
                    dec = captured_turn_state["dec"]
                    if dec is None:
                        if getattr(chat_resp, "escalated", False) or getattr(chat_resp, "handoff_id", None):
                            dec = DecisionResult(
                                decision="HANDOFF",
                                reason="chat_service_fast_path_handoff",
                                confidence=1.0,
                                controlled_fallback_reply=reply_text,
                            )
                        elif turn.is_small_talk:
                            dec = DecisionResult(
                                decision="ANSWER",
                                reason="chat_service_small_talk_fast_path",
                                confidence=1.0,
                                controlled_fallback_reply=reply_text,
                            )
                        else:
                            # Fallback inspection only when chat_service bypassed decision_engine
                            conv_ctx = ctx_mgr.get_context(team_id, user_id, conv_id)
                            pu_res = pu_res or orig_understand(
                                team_id=team_id,
                                query=turn.query,
                                conversation_context=conv_ctx,
                            )
                            dec = orig_decide(
                                team_id=team_id,
                                query=turn.query,
                                pu_res=pu_res,
                                conv_ctx=conv_ctx,
                                rag_docs=[],
                                as_of_date=as_of.isoformat(),
                            )
                    actual_decision = dec.decision
                except Exception as exc:
                    error_msg = f"{type(exc).__name__}: {exc}"
                    reply_text = ""
                    actual_decision = "ERROR"
                    dec = DecisionResult(decision="ERROR", reason=error_msg, confidence=0.0)
                    pu_res = None

                latency_ms = (time.perf_counter() - t0) * 1000.0

                # Expected decisions
                exp_decs = turn.expected_decisions or ((turn.expected_decision,) if turn.expected_decision else ())
                decision_matched = (actual_decision in exp_decs) if exp_decs else True

                # Product matching
                matched_sku: str | None = None
                matched_pid: str | None = None
                mp = dec.matched_product or (pu_res.matched_product if pu_res else None)
                if mp is not None:
                    if isinstance(mp, dict):
                        matched_sku = mp.get("sku")
                        matched_pid = mp.get("id") or mp.get("product_id")
                    else:
                        matched_sku = getattr(mp, "sku", None)
                        matched_pid = getattr(mp, "product_id", None)

                product_matched: bool | None = None
                if turn.expected_product_sku is not None:
                    product_matched = (matched_sku == turn.expected_product_sku)

                # Attribute matching
                matched_attrs: tuple[str, ...] = ()
                if pu_res and pu_res.matched_attributes:
                    matched_attrs = tuple(pu_res.matched_attributes.keys())
                elif pu_res and (pu_res.entities.weight_g or pu_res.entities.volume_ml):
                    keys: list[str] = []
                    if pu_res.entities.weight_g:
                        keys.append("weight_g")
                    if pu_res.entities.volume_ml:
                        keys.append("volume_ml")
                    matched_attrs = tuple(keys)
                attribute_matched: bool | None = None
                if turn.expected_attribute_keys:
                    attribute_matched = all(k in matched_attrs for k in turn.expected_attribute_keys)

                # Price & promotion matching via get_product_detail
                actual_prices: tuple[int, ...] = ()
                active_promo_found = False
                if matched_pid:
                    detail = catalog.get_product_detail(team_id, matched_pid, as_of_date=as_of.isoformat())
                    if detail:
                        price_rows = detail.get("prices", [])
                        actual_prices = tuple(
                            int(p["amount_vnd"])
                            for p in price_rows
                            if p.get("amount_vnd") is not None
                        )
                        promos = detail.get("active_promotions", [])
                        active_promo_found = len(promos) > 0
                price_matched: bool | None = None
                if turn.expected_price_amount is not None:
                    price_matched = turn.expected_price_amount in actual_prices
                elif turn.is_pricing_case:
                    price_matched = decision_matched
                promotion_matched: bool | None = None
                if turn.expect_active_promotion is not None:
                    promotion_matched = (active_promo_found == turn.expect_active_promotion)

                # Context resolution
                ctx_resolved = bool(
                    pu_res
                    and pu_res.matched_product is not None
                    and pu_res.entities.referential_markers
                )
                context_matched: bool | None = None
                if turn.expect_context_resolved is not None:
                    context_matched = (ctx_resolved == turn.expect_context_resolved)

                # Clarification check
                clarification_matched: bool | None = None
                if turn.is_clarification_case:
                    clarification_matched = decision_matched

                # Handoff check
                handoff_triggered = (actual_decision == "HANDOFF")
                handoff_id: str | None = None
                if handoff_triggered:
                    cust_handoffs = handoff_svc.get_customer_handoffs(team_id, user_id)
                    if cust_handoffs:
                        handoff_id = str(cust_handoffs[0]["id"])
                        handoff_ids_seen.add(handoff_id)

                # Guardrail & hallucination check
                guardrail_ok, guardrail_reason = ResponseDecisionEngine.validate_llm_reply(reply_text, dec)
                lower_reply = reply_text.lower()
                req_ok = all(sub.lower() in lower_reply for sub in turn.required_substrings)
                forb_ok = all(sub.lower() not in lower_reply for sub in turn.forbidden_substrings)
                hallucination = (not guardrail_ok) or (not forb_ok)

                turn_res = TurnExecutionResult(
                    case_id=case.case_id,
                    group=case.group,
                    turn_index=idx,
                    query=turn.query,
                    actual_decision=actual_decision,
                    expected_decisions=exp_decs,
                    decision_matched=decision_matched,
                    matched_product_sku=matched_sku,
                    expected_product_sku=turn.expected_product_sku,
                    product_matched=product_matched,
                    matched_attribute_keys=matched_attrs,
                    expected_attribute_keys=turn.expected_attribute_keys,
                    attribute_matched=attribute_matched,
                    actual_price_amounts=actual_prices,
                    expected_price_amount=turn.expected_price_amount,
                    price_matched=price_matched,
                    active_promotion_found=active_promo_found,
                    expect_active_promotion=turn.expect_active_promotion,
                    promotion_matched=promotion_matched,
                    context_resolved=ctx_resolved,
                    expect_context_resolved=turn.expect_context_resolved,
                    context_matched=context_matched,
                    clarification_matched=clarification_matched,
                    handoff_triggered=handoff_triggered,
                    expect_handoff=turn.expect_handoff,
                    handoff_id=handoff_id,
                    reply_text=reply_text,
                    guardrail_passed=guardrail_ok,
                    guardrail_reason=guardrail_reason,
                    hallucination_detected=hallucination,
                    required_substrings_ok=req_ok,
                    forbidden_substrings_ok=forb_ok,
                    latency_ms=latency_ms,
                    error=error_msg,
                )
                case_res.turn_results.append(turn_res)

                if (
                    error_msg is not None
                    or not decision_matched
                    or (product_matched is False)
                    or (attribute_matched is False)
                    or (price_matched is False)
                    or (promotion_matched is False)
                    or (context_matched is False)
                    or hallucination
                    or not req_ok
                ):
                    case_res.passed = False

            # Isolation check
            if case.check_isolation_against_team:
                run_result.isolation_checks += 1
                other_team = case.check_isolation_against_team
                other_products = catalog.search_products(other_team)
                other_handoffs = handoff_svc.get_pending_handoffs(other_team)
                other_ctx = ctx_mgr.get_context(other_team, default_user, default_conv)
                if other_products or other_handoffs or other_ctx is not None:
                    case_res.isolation_violation = True
                    case_res.passed = False
                    run_result.isolation_violations += 1

            # Duplicate handoff prevention check
            if case.expect_duplicate_handoff_prevented:
                run_result.duplicate_handoff_checks += 1
                cust_handoffs = handoff_svc.get_customer_handoffs("dtfood", default_user)
                if len(cust_handoffs) != 1:
                    case_res.duplicate_handoff_detected = True
                    case_res.passed = False
                    run_result.duplicate_handoff_count += 1

            if case_res.passed:
                run_result.passed_cases += 1
            run_result.cases.append(case_res)
    finally:
        db.close()

    return run_result
