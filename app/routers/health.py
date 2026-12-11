from fastapi import APIRouter, Request

router = APIRouter(tags=["Health"])


@router.get("/")
async def root_info(request: Request) -> dict[str, str]:
    settings = getattr(request.app.state, "settings", None)
    app_name = settings.app_name if settings is not None else "DT Chatbot API"
    return {
        "name": app_name,
        "version": "0.2.0",
        "docs": "/docs",
        "health": "/health",
    }


@router.get("/health")
async def health_check() -> dict[str, str]:
    return {"status": "ok"}
