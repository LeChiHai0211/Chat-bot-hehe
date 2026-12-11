from app.routers.chat import router as chat_router
from app.routers.health import router as health_router
from app.routers.knowledge import router as knowledge_router

__all__ = ["chat_router", "health_router", "knowledge_router"]
