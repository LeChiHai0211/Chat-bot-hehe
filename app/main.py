"""FastAPI application factory and lifespan orchestration."""

from __future__ import annotations

from contextlib import asynccontextmanager
import logging
from typing import Any

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import Settings, get_settings
from app.db import Database
from app.routers import chat_router, health_router, knowledge_router
from app.services.chat_service import ChatService
from app.services.integrations.google_sheet import GoogleSheetOrderSink, WebhookOrderSink
from app.services.integrations.messenger import create_messenger_router
from app.services.knowledge_service import KnowledgeService
from app.services.orders.order_draft import OrderDraftService
from app.services.orders.order_outbox import OrderOutboxWorker
from app.services.orders.order_service import OrderService
from app.services.providers.embedding import HuggingFaceEmbeddingProvider
from app.services.queue import MessengerDispatcher, MessengerQueueStore, MessengerQueueWorker
from app.services.rag_service import RAGService


logger = logging.getLogger(__name__)


class _LazyChatService:
    """Delegates Messenger background chat calls to the lifespan-initialized ChatService."""

    def __init__(self, fastapi_app: FastAPI) -> None:
        self._app = fastapi_app

    def get_conversation_lock(self, team_id: str, user_id: str, conversation_id: str) -> Any:
        return self._app.state.chat_service.get_conversation_lock(
            team_id=team_id,
            user_id=user_id,
            conversation_id=conversation_id,
        )

    def is_new_conversation(self, team_id: str, user_id: str, conversation_id: str) -> bool:
        return self._app.state.chat_service.is_new_conversation(
            team_id=team_id,
            user_id=user_id,
            conversation_id=conversation_id,
        )

    def is_pure_greeting(self, question: str) -> bool:
        return self._app.state.chat_service.is_pure_greeting(question)

    def record_direct_reply(
        self,
        team_id: str,
        user_id: str,
        conversation_id: str,
        question: str,
        answer: str,
    ) -> Any:
        return self._app.state.chat_service.record_direct_reply(
            team_id=team_id,
            user_id=user_id,
            conversation_id=conversation_id,
            question=question,
            answer=answer,
        )

    def chat(
        self,
        team_id: str,
        user_id: str,
        conversation_id: str,
        question: str,
        *,
        greeting_already_sent: bool = False,
    ) -> Any:
        return self._app.state.chat_service.chat(
            team_id=team_id,
            user_id=user_id,
            conversation_id=conversation_id,
            question=question,
            greeting_already_sent=greeting_already_sent,
        )


def create_app(
    settings: Settings | None = None,
    embeddings: Any = None,
    llm: Any = None,
) -> FastAPI:
    """Create and configure the FastAPI application instance."""
    resolved_settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(fastapi_app: FastAPI):
        db = Database(resolved_settings.db_path)
        embedding_provider = (
            HuggingFaceEmbeddingProvider(
                model_name=resolved_settings.embedding_model,
            )
            if embeddings is None and resolved_settings.embedding_provider == "huggingface"
            else None
        )
        rag_service = RAGService(
            db=db,
            faiss_dir=resolved_settings.faiss_dir,
            embedding_model=resolved_settings.embedding_model,
            embeddings=embeddings,
            embedding_provider=embedding_provider,
            rag_cache_enabled=resolved_settings.rag_cache_enabled,
            rag_cache_ttl=resolved_settings.rag_cache_ttl,
        )
        knowledge_service = KnowledgeService(
            db=db,
            rag_service=rag_service,
            data_dir=resolved_settings.data_dir,
            default_team_id=resolved_settings.default_team_id,
        )
        if resolved_settings.seed_on_startup:
            knowledge_service.seed_default_data()

        if resolved_settings.warmup_on_startup:
            try:
                rag_service.warmup(team_id=resolved_settings.default_team_id)
            except Exception as exc:
                logger.warning("Startup RAG warm-up failed: %s", exc)

        order_sinks: dict[str, Any] = {}
        if resolved_settings.enable_google_sheet and resolved_settings.google_sheet_id:
            order_sinks["google_sheet"] = GoogleSheetOrderSink(
                sheet_id=resolved_settings.google_sheet_id,
                credentials_path=resolved_settings.google_credentials_path,
            )
        if resolved_settings.order_webhook_url.strip():
            order_sinks["webhook"] = WebhookOrderSink(
                webhook_url=resolved_settings.order_webhook_url,
                webhook_secret=resolved_settings.order_webhook_secret,
            )

        order_draft_service = OrderDraftService(
            db, default_ttl_hours=resolved_settings.chat_history_ttl_hours
        )
        order_service = OrderService(db, resolved_settings)
        outbox_worker = OrderOutboxWorker(db=db, sinks=order_sinks)

        chat_service = ChatService(
            db=db,
            knowledge_service=knowledge_service,
            rag_service=rag_service,
            settings=resolved_settings,
            llm=llm,
            order_service=order_service,
            outbox_worker=outbox_worker,
            order_draft_service=order_draft_service,
        )

        messenger_queue_store = MessengerQueueStore(
            db=db,
            debounce_seconds=resolved_settings.messenger_debounce_seconds,
            grace_period_seconds=resolved_settings.messenger_grace_period_seconds,
            max_wait_seconds=resolved_settings.messenger_max_wait_seconds,
        )
        messenger_dispatcher = MessengerDispatcher(
            settings=resolved_settings,
            chat_service=chat_service,
        )
        messenger_queue_worker = MessengerQueueWorker(
            queue_store=messenger_queue_store,
            dispatcher=messenger_dispatcher,
            max_concurrency=resolved_settings.messenger_max_concurrency,
        )

        fastapi_app.state.settings = resolved_settings
        fastapi_app.state.db = db
        fastapi_app.state.rag_service = rag_service
        fastapi_app.state.knowledge_service = knowledge_service
        fastapi_app.state.order_draft_service = order_draft_service
        fastapi_app.state.order_service = order_service
        fastapi_app.state.outbox_worker = outbox_worker
        fastapi_app.state.chat_service = chat_service
        fastapi_app.state.messenger_queue_store = messenger_queue_store
        fastapi_app.state.messenger_queue_worker = messenger_queue_worker

        if resolved_settings.order_sync_enabled and order_sinks and not resolved_settings.order_sync_dispatch_in_test:
            outbox_worker.start()
        if resolved_settings.enable_messenger and not resolved_settings.messenger_sync_drain_in_test:
            messenger_queue_worker.start()

        try:
            yield
        finally:
            messenger_queue_worker.stop()
            outbox_worker.stop()
            db.close()

    fastapi_app = FastAPI(
        title=resolved_settings.app_name,
        version="0.2.0",
        lifespan=lifespan,
    )
    fastapi_app.state.settings = resolved_settings

    fastapi_app.add_middleware(
        CORSMiddleware,
        allow_origins=resolved_settings.parse_cors_origins(),
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    fastapi_app.include_router(health_router)
    fastapi_app.include_router(knowledge_router)
    fastapi_app.include_router(chat_router)

    if resolved_settings.enable_messenger:
        fastapi_app.include_router(
            create_messenger_router(resolved_settings, _LazyChatService(fastapi_app))  # type: ignore[arg-type]
        )

    return fastapi_app


app = create_app()
