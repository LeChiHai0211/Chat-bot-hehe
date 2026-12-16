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
from app.services.embeddings import build_embeddings
from app.services.integrations.messenger import create_messenger_router
from app.services.knowledge_service import KnowledgeService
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
        resolved_embeddings = (
            embeddings if embeddings is not None else build_embeddings(resolved_settings)
        )
        rag_service = RAGService(
            db=db,
            faiss_dir=resolved_settings.faiss_dir,
            embedding_model=resolved_settings.resolved_embedding_model(),
            embeddings=resolved_embeddings,
        )
        knowledge_service = KnowledgeService(
            db=db,
            rag_service=rag_service,
            data_dir=resolved_settings.data_dir,
            default_team_id=resolved_settings.default_team_id,
        )
        if resolved_settings.seed_on_startup:
            try:
                knowledge_service.seed_default_data()
            except Exception as exc:
                logger.warning("Startup default data seeding failed: %s", exc)

        if resolved_settings.warmup_on_startup:
            try:
                rag_service.warmup(team_id=resolved_settings.default_team_id)
            except Exception as exc:
                logger.warning("Startup RAG warm-up failed: %s", exc)

        if resolved_settings.warmup_on_startup:
            try:
                rag_service.warmup(team_id=resolved_settings.default_team_id)
            except Exception as exc:
                logger.warning("Startup RAG warm-up failed: %s", exc)

        chat_service = ChatService(
            db=db,
            knowledge_service=knowledge_service,
            rag_service=rag_service,
            settings=resolved_settings,
            llm=llm,
        )

        fastapi_app.state.settings = resolved_settings
        fastapi_app.state.db = db
        fastapi_app.state.rag_service = rag_service
        fastapi_app.state.knowledge_service = knowledge_service
        fastapi_app.state.chat_service = chat_service

        try:
            yield
        finally:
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
