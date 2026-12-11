from __future__ import annotations

import logging
from collections import deque
from typing import TYPE_CHECKING

import requests
from fastapi import APIRouter, BackgroundTasks, HTTPException, Request, Response

from app.config import Settings

if TYPE_CHECKING:
    from app.services.chat_service import ChatService

logger = logging.getLogger(__name__)

GRAPH_MESSAGES_URL = "https://graph.facebook.com/v21.0/me/messages"


def create_messenger_router(settings: Settings, chat_service: ChatService) -> APIRouter:
    """Create Facebook Messenger webhook router with deduplication and background replies."""
    router = APIRouter(tags=["Messenger"])
    processed_mids: deque[str] = deque(maxlen=1000)

    def send_facebook_message(recipient_id: str, text: str) -> None:
        if not settings.page_access_token:
            logger.warning("Missing PAGE_ACCESS_TOKEN; skipping Messenger reply to %s", recipient_id)
            return
        payload = {
            "messaging_type": "RESPONSE",
            "recipient": {"id": recipient_id},
            "message": {"text": text},
        }
        try:
            response = requests.post(
                GRAPH_MESSAGES_URL,
                params={"access_token": settings.page_access_token},
                json=payload,
                headers={"Content-Type": "application/json"},
                timeout=15,
            )
            if response.status_code != 200:
                logger.error(
                    "Failed to send Messenger reply to %s (status=%s): %s",
                    recipient_id,
                    response.status_code,
                    response.text,
                )
        except Exception:
            logger.exception("Error calling Facebook Graph API for recipient %s", recipient_id)

    def process_and_reply(sender_id: str, message_text: str) -> None:
        try:
            reply = chat_service.chat(
                team_id=settings.default_team_id,
                user_id=sender_id,
                conversation_id=f"fb:{sender_id}",
                question=message_text,
            )
            send_facebook_message(sender_id, reply.answer)
        except Exception:
            logger.exception("Failed processing Messenger event for sender %s", sender_id)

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
    async def handle_messages(request: Request, background_tasks: BackgroundTasks) -> Response:
        body = await request.json()
        if body.get("object") != "page":
            raise HTTPException(status_code=404, detail="Not a page event")

        for entry in body.get("entry", []):
            page_id = entry.get("id")
            for messaging_event in entry.get("messaging", []):
                message = messaging_event.get("message")
                if not message or message.get("is_echo"):
                    continue

                mid = message.get("mid")
                if mid:
                    if mid in processed_mids:
                        continue
                    processed_mids.append(mid)

                sender_id = messaging_event.get("sender", {}).get("id")
                if not sender_id or (page_id and str(sender_id) == str(page_id)):
                    continue

                message_text = str(message.get("text", "")).strip()
                if message_text:
                    background_tasks.add_task(process_and_reply, str(sender_id), message_text)

        return Response(content="EVENT_RECEIVED", status_code=200)

    return router
