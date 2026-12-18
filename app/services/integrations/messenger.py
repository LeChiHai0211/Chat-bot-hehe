"""Facebook Messenger webhook router backed by SQLite persistent queue."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
from typing import TYPE_CHECKING, Any

import requests  # noqa: F401  # Preserved for test monkeypatching & per-thread dispatch compatibility
from fastapi import APIRouter, HTTPException, Request, Response

from app.config import Settings

if TYPE_CHECKING:
    from app.services.chat_service import ChatService
    from app.services.queue.message_queue import MessengerQueueStore
    from app.services.queue.worker import MessengerQueueWorker

logger = logging.getLogger(__name__)

GRAPH_MESSAGES_URL = "https://graph.facebook.com/v21.0/me/messages"


def create_messenger_router(
    settings: Settings,
    chat_service: ChatService,
    *,
    queue_store_getter: Any = None,
    queue_worker_getter: Any = None,
) -> APIRouter:
    """Create Facebook Messenger webhook router with HMAC verification and persistent SQLite queue."""
    router = APIRouter(tags=["Messenger"])
    app_secret = settings.messenger_app_secret.strip()
    if not app_secret:
        logger.warning(
            "MESSENGER_APP_SECRET is not set; Messenger webhook POST signatures will not be verified"
        )

    @router.get("/webhook")
    @router.get("/webhook/messenger")
    async def verify_webhook(request: Request) -> Response:
        params = request.query_params
        if (
            settings.verify_token
            and params.get("hub.mode") == "subscribe"
            and params.get("hub.verify_token") == settings.verify_token
        ):
            return Response(content=params.get("hub.challenge", ""), media_type="text/plain")
        raise HTTPException(status_code=403, detail="Verification token mismatch")

    @router.post("/webhook")
    @router.post("/webhook/messenger")
    async def handle_messages(request: Request) -> Response:
        raw_body = await request.body()
        if app_secret:
            sig_header = request.headers.get("X-Hub-Signature-256", "").strip()
            expected_sig = "sha256=" + hmac.new(
                app_secret.encode("utf-8"),
                raw_body,
                hashlib.sha256,
            ).hexdigest()
            if not sig_header or not hmac.compare_digest(sig_header, expected_sig):
                raise HTTPException(status_code=403, detail="Invalid webhook signature")

        try:
            body = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise HTTPException(status_code=400, detail="Invalid JSON payload") from exc

        if body.get("object") != "page":
            raise HTTPException(status_code=404, detail="Not a page event")

        queue_store: MessengerQueueStore | None = (
            queue_store_getter() if callable(queue_store_getter) else getattr(request.app.state, "messenger_queue_store", None)
        )
        queue_worker: MessengerQueueWorker | None = (
            queue_worker_getter() if callable(queue_worker_getter) else getattr(request.app.state, "messenger_queue_worker", None)
        )
        if queue_store is None:
            raise HTTPException(status_code=503, detail="Messenger queue not initialized")

        team_id = settings.default_team_id
        enqueued_any = False

        for entry in body.get("entry", []):
            page_id = entry.get("id")
            for messaging_event in entry.get("messaging", []):
                message = messaging_event.get("message")
                if not message or message.get("is_echo"):
                    continue

                sender_id = messaging_event.get("sender", {}).get("id")
                if not sender_id or (page_id and str(sender_id) == str(page_id)):
                    continue

                message_text = str(message.get("text", "")).strip()
                attachments = message.get("attachments") or []
                has_attachment = bool(attachments)
                if not message_text and not has_attachment:
                    continue

                raw_ts = messaging_event.get("timestamp")
                try:
                    meta_ts = int(raw_ts) if raw_ts is not None else int(time.time() * 1000)
                except (TypeError, ValueError):
                    meta_ts = int(time.time() * 1000)

                mid = str(message.get("mid") or "").strip()
                if not mid:
                    # Fallback deterministic mid if Meta event omitted mid
                    mid = "auto-" + hashlib.sha256(
                        f"{sender_id}:{meta_ts}:{message_text}".encode("utf-8")
                    ).hexdigest()[:24]

                inserted, _ = queue_store.enqueue(
                    team_id=team_id,
                    sender_id=str(sender_id),
                    mid=mid,
                    meta_timestamp=meta_ts,
                    payload={
                        "text": message_text,
                        "has_attachment": has_attachment,
                    },
                )
                if inserted:
                    enqueued_any = True

        if (
            enqueued_any
            and settings.app_env.strip().lower() == "test"
            and settings.messenger_sync_drain_in_test
            and queue_worker is not None
        ):
            queue_worker.process_once(ignore_debounce=True)

        return Response(content="EVENT_RECEIVED", status_code=200)

    return router
